package syncer

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"github.com/dropbox/dropbox-sdk-go-unofficial/v6/dropbox"
	"github.com/dropbox/dropbox-sdk-go-unofficial/v6/dropbox/files"
	dropboxoauth "github.com/dropbox/dropbox-sdk-go-unofficial/v6/dropbox/oauth"
	"golang.org/x/oauth2"
	"golang.org/x/text/unicode/norm"

	"doc-scanner/internal/config"
	"doc-scanner/internal/storage"
)

const (
	productReport           = storage.DocTypeProductReport
	candleReport            = storage.DocTypeCandleReport
	localBackfillBatchLimit = 200 // Maximum number of recent documents restored per sync.
)

type contextFilesClient interface {
	ListFolderContext(context.Context, *files.ListFolderArg) (*files.ListFolderResult, error)
	ListFolderContinueContext(context.Context, *files.ListFolderContinueArg) (*files.ListFolderResult, error)
	DownloadContext(context.Context, *files.DownloadArg) (*files.FileMetadata, io.ReadCloser, error)
}

type Syncer struct {
	repository *storage.Repository
	config     config.Config
	logger     *slog.Logger

	tokenMu      sync.Mutex
	tokenSources map[string]*dropboxoauth.CachedTokenSource
}

func New(repository *storage.Repository, cfg config.Config, logger *slog.Logger) *Syncer {
	return &Syncer{
		repository:   repository,
		config:       cfg,
		logger:       logger,
		tokenSources: make(map[string]*dropboxoauth.CachedTokenSource),
	}
}

func (s *Syncer) SyncAll(ctx context.Context) error {
	states, err := s.repository.ActiveSyncStates(ctx)
	if err != nil {
		return fmt.Errorf("load active Dropbox folders: %w", err)
	}
	var syncErrors []error
	if len(states) == 0 {
		s.logger.Info("No active Dropbox folders to synchronize")
	} else {
		var wg sync.WaitGroup
		errorsCh := make(chan error, len(states))
		for _, state := range states {
			state := state
			wg.Add(1)
			go func() {
				defer wg.Done()
				if err := s.syncFolder(ctx, state); err != nil {
					errorsCh <- err
				}
			}()
		}
		wg.Wait()
		close(errorsCh)
		for err := range errorsCh {
			syncErrors = append(syncErrors, err)
		}
	}
	if err := s.ensureLocalFiles(ctx); err != nil {
		syncErrors = append(syncErrors, err)
	}
	return errors.Join(syncErrors...)
}

func (s *Syncer) ensureLocalFiles(ctx context.Context) error {
	return s.ensureLocalFilesWithClient(ctx, nil)
}

func (s *Syncer) ensureLocalFilesWithClient(
	ctx context.Context,
	client contextFilesClient,
) error {
	documents, err := s.repository.RecentIncomingDocuments(ctx, localBackfillBatchLimit)
	if err != nil {
		return err
	}

	for _, document := range documents {
		targetDir, targetPath, err := localPathForDocument(s.config.DownloadDir, document)
		if err != nil {
			return err
		}
		info, err := os.Stat(targetPath)
		switch {
		case err == nil && info.IsDir():
			return fmt.Errorf("local document path %q is a directory", targetPath)
		case err == nil && info.Size() > 0:
			continue
		case err != nil && !errors.Is(err, os.ErrNotExist):
			return fmt.Errorf("inspect local document %q: %w", targetPath, err)
		}

		if client == nil {
			client, err = s.filesClient(ctx)
			if err != nil {
				initErr := fmt.Errorf("create Dropbox client for local file recovery: %w", err)
				markErr := s.repository.MarkDocumentErrorByDropboxID(
					ctx,
					document.DropboxID,
					"Не удалось инициализировать клиент Dropbox: "+err.Error(),
				)
				if markErr != nil {
					return errors.Join(initErr, markErr)
				}
				return initErr
			}
		}
		if err := downloadStoredDocument(ctx, client, document, targetDir, targetPath); err != nil {
			markErr := s.repository.MarkDocumentErrorByDropboxID(
				ctx,
				document.DropboxID,
				"Не удалось скачать документ из Dropbox: "+err.Error(),
			)
			if markErr != nil {
				s.logger.Warn(
					"Failed to mark Dropbox document as error during local backfill",
					"dropbox_file_id", document.DropboxID,
					"original_name", document.OriginalName,
					"download_error", err,
					"mark_error", markErr,
				)
			} else {
				s.logger.Warn(
					"Skipped unavailable Dropbox file during local backfill",
					"dropbox_file_id", document.DropboxID,
					"original_name", document.OriginalName,
					"error", err,
				)
			}
			continue
		}
	}
	return nil
}

func (s *Syncer) syncFolder(ctx context.Context, state storage.SyncState) error {
	cursor := ""
	if state.Cursor.Valid {
		cursor = state.Cursor.String
	}

	newCursor, err := s.syncFolderContents(ctx, state, cursor)
	if err != nil {
		if updateErr := s.repository.UpdateSyncError(ctx, state.ID, err); updateErr != nil {
			s.logger.Error(
				"Dropbox folder sync failed and its error could not be saved",
				"folder_id", state.ID,
				"folder_path", state.FolderPath,
				"error", err,
				"state_update_error", updateErr,
			)
			return errors.Join(
				fmt.Errorf("sync Dropbox folder %q: %w", state.FolderPath, err),
				updateErr,
			)
		}
		s.logger.Error(
			"Dropbox folder sync failed",
			"folder_id", state.ID,
			"folder_path", state.FolderPath,
			"error", err,
		)
		return fmt.Errorf("sync Dropbox folder %q: %w", state.FolderPath, err)
	}

	if err := s.repository.UpdateSyncSuccess(ctx, state.ID, newCursor, time.Now().UTC()); err != nil {
		s.logger.Error(
			"Dropbox folder synced but its state could not be saved",
			"folder_id", state.ID,
			"folder_path", state.FolderPath,
			"error", err,
		)
		return fmt.Errorf("save Dropbox sync state for folder %q: %w", state.FolderPath, err)
	}
	s.logger.Info(
		"Dropbox folder synchronized",
		"folder_id", state.ID,
		"document_type", state.DocumentType,
		"folder_path", state.FolderPath,
	)
	return nil
}

func (s *Syncer) syncFolderContents(
	ctx context.Context,
	state storage.SyncState,
	cursor string,
) (string, error) {
	if state.DocumentType != productReport && state.DocumentType != candleReport {
		return "", fmt.Errorf("unsupported document type %q", state.DocumentType)
	}
	if strings.TrimSpace(state.FolderPath) == "" {
		return "", errors.New("Dropbox folder path is empty")
	}
	client, err := s.filesClient(ctx)
	if err != nil {
		return "", err
	}

	var result *files.ListFolderResult
	if cursor == "" {
		result, err = client.ListFolderContext(ctx, &files.ListFolderArg{
			Path:      normalizedDropboxPath(state.FolderPath),
			Recursive: true,
		})
	} else {
		result, err = client.ListFolderContinueContext(
			ctx,
			&files.ListFolderContinueArg{Cursor: cursor},
		)
	}
	if err != nil {
		return "", fmt.Errorf("list Dropbox folder %q: %w", state.FolderPath, err)
	}

	for {
		for _, entry := range result.Entries {
			file, ok := entry.(*files.FileMetadata)
			if !ok {
				continue
			}
			entryPath := file.PathLower
			if entryPath == "" {
				entryPath = file.PathDisplay
			}
			if entryPath != "" && !isDropboxPathWithin(state.FolderPath, entryPath) {
				return "", fmt.Errorf(
					"Dropbox returned file %q outside folder %q",
					file.Name,
					state.FolderPath,
				)
			}
			if err := s.downloadFile(ctx, client, state.DocumentType, file); err != nil {
				return "", err
			}
		}

		if !result.HasMore {
			return result.Cursor, nil
		}
		result, err = client.ListFolderContinueContext(
			ctx,
			&files.ListFolderContinueArg{Cursor: result.Cursor},
		)
		if err != nil {
			return "", fmt.Errorf("continue listing Dropbox folder %q: %w", state.FolderPath, err)
		}
	}
}

func (s *Syncer) downloadFile(
	ctx context.Context,
	client contextFilesClient,
	documentType string,
	file *files.FileMetadata,
) error {
	if file.Id == "" {
		return errors.New("Dropbox returned a file without an ID")
	}
	if file.Name == "" || file.Name == "." || file.Name == ".." ||
		strings.ContainsAny(file.Name, `/\`) || filepath.Base(file.Name) != file.Name {
		return fmt.Errorf("Dropbox returned an unsafe filename %q", file.Name)
	}
	if file.Size > uint64(^uint64(0)>>1) {
		return fmt.Errorf("file %q is too large to store", file.Name)
	}
	if documentType != productReport && documentType != candleReport {
		return fmt.Errorf("unsupported document type %q", documentType)
	}

	displayPath := file.PathDisplay
	if displayPath == "" {
		displayPath = file.PathLower
	}
	if displayPath == "" {
		displayPath = file.Name
	}

	targetDir := filepath.Join(s.config.DownloadDir, documentType)
	localName := safeLocalFilename(file.Id, file.Name)
	targetPath := filepath.Join(targetDir, localName)
	storedHash, exists, err := s.repository.StoredContentHash(ctx, file.Id)
	if err != nil {
		return err
	}
	contentChanged := exists && file.ContentHash != "" && storedHash != file.ContentHash
	info, err := os.Stat(targetPath)
	switch {
	case err == nil && info.IsDir():
		return fmt.Errorf("local document path %q is a directory", targetPath)
	case err == nil && info.Size() > 0 && !contentChanged:
		return s.insertIncomingDocument(
			ctx, documentType, file, displayPath, localName, int64(file.Size),
		)
	case err != nil && !errors.Is(err, os.ErrNotExist):
		return fmt.Errorf("inspect local document %q: %w", targetPath, err)
	}

	if _, err := downloadToPath(
		ctx, client, file.Id, file.Name, &file.Size, targetDir, targetPath, contentChanged,
	); err != nil {
		return err
	}
	return s.insertIncomingDocument(
		ctx, documentType, file, displayPath, localName, int64(file.Size),
	)
}

func (s *Syncer) insertIncomingDocument(
	ctx context.Context,
	documentType string,
	file *files.FileMetadata,
	displayPath string,
	localName string,
	fileSize int64,
) error {
	localFile := filepath.ToSlash(filepath.Join("dropbox", documentType, localName))
	_, err := s.repository.InsertIncomingDocument(ctx, storage.IncomingDocument{
		DocumentType: documentType,
		DropboxID:    file.Id,
		ContentHash:  file.ContentHash,
		OriginalName: file.Name,
		DropboxPath:  displayPath,
		LocalFile:    localFile,
		FileSize:     fileSize,
		CreatedAt:    time.Now().UTC(),
	})
	if err != nil {
		return err
	}
	return nil
}

func localPathForDocument(downloadDir string, document storage.IncomingDocument) (string, string, error) {
	if document.DropboxID == "" {
		return "", "", errors.New("incoming document has no Dropbox file ID")
	}
	if document.DocumentType != productReport && document.DocumentType != candleReport {
		return "", "", fmt.Errorf("unsupported document type %q", document.DocumentType)
	}
	localName := safeLocalFilename(document.DropboxID, document.OriginalName)
	expectedLocalFile := filepath.ToSlash(
		filepath.Join("dropbox", document.DocumentType, localName),
	)
	if document.LocalFile != expectedLocalFile {
		return "", "", fmt.Errorf(
			"incoming document %q has unexpected local path %q",
			document.DropboxID,
			document.LocalFile,
		)
	}
	targetDir := filepath.Join(downloadDir, document.DocumentType)
	return targetDir, filepath.Join(targetDir, localName), nil
}

func downloadStoredDocument(
	ctx context.Context,
	client contextFilesClient,
	document storage.IncomingDocument,
	targetDir string,
	targetPath string,
) error {
	if _, err := downloadToPath(
		ctx,
		client,
		document.DropboxID,
		document.OriginalName,
		nil,
		targetDir,
		targetPath,
		false,
	); err != nil {
		return err
	}
	return nil
}

func downloadToPath(
	ctx context.Context,
	client contextFilesClient,
	fileID string,
	fileName string,
	expectedSize *uint64,
	targetDir string,
	targetPath string,
	overwrite bool,
) (int64, error) {
	metadata, content, err := client.DownloadContext(ctx, files.NewDownloadArg(fileID))
	if err != nil {
		if content != nil {
			_ = content.Close()
		}
		return 0, fmt.Errorf("download Dropbox file %q (%s): %w", fileName, fileID, err)
	}
	if content == nil {
		return 0, fmt.Errorf("Dropbox returned no content for file %q (%s)", fileName, fileID)
	}
	contentClosed := false
	defer func() {
		if !contentClosed {
			_ = content.Close()
		}
	}()
	if metadata == nil || metadata.Id != fileID {
		return 0, fmt.Errorf("Dropbox returned unexpected metadata for file %q (%s)", fileName, fileID)
	}
	if metadata.Size > uint64(^uint64(0)>>1) {
		return 0, fmt.Errorf("file %q is too large to store", fileName)
	}
	if expectedSize != nil && metadata.Size != *expectedSize {
		return 0, fmt.Errorf(
			"Dropbox file %q changed size during download: got %d, expected %d",
			fileName,
			metadata.Size,
			*expectedSize,
		)
	}
	if err := os.MkdirAll(targetDir, 0o755); err != nil {
		return 0, fmt.Errorf("create download directory for %q: %w", fileName, err)
	}
	tempFile, err := os.CreateTemp(targetDir, ".doc-scanner-*.tmp")
	if err != nil {
		return 0, fmt.Errorf("create temporary file for %q: %w", fileName, err)
	}
	tempPath := tempFile.Name()
	defer os.Remove(tempPath)

	written, copyErr := io.Copy(tempFile, content)
	if copyErr != nil {
		_ = tempFile.Close()
		return 0, fmt.Errorf("write downloaded file %q: %w", fileName, copyErr)
	}
	if err := content.Close(); err != nil {
		contentClosed = true
		_ = tempFile.Close()
		return 0, fmt.Errorf("close downloaded content for %q: %w", fileName, err)
	}
	contentClosed = true
	if uint64(written) != metadata.Size {
		_ = tempFile.Close()
		return 0, fmt.Errorf(
			"downloaded file %q has size %d, Dropbox reported %d",
			fileName,
			written,
			metadata.Size,
		)
	}
	if err := tempFile.Sync(); err != nil {
		_ = tempFile.Close()
		return 0, fmt.Errorf("sync downloaded file %q to disk: %w", fileName, err)
	}
	if err := tempFile.Close(); err != nil {
		return 0, fmt.Errorf("close downloaded file %q: %w", fileName, err)
	}

	if info, err := os.Stat(targetPath); err == nil {
		if info.IsDir() {
			return 0, fmt.Errorf("local document path %q is a directory", targetPath)
		}
		if info.Size() > 0 && !overwrite {
			return written, nil
		}
		if err := os.Remove(targetPath); err != nil {
			return 0, fmt.Errorf("remove empty local document %q: %w", targetPath, err)
		}
	} else if !errors.Is(err, os.ErrNotExist) {
		return 0, fmt.Errorf("inspect local document %q: %w", targetPath, err)
	}
	if err := os.Rename(tempPath, targetPath); err != nil {
		if info, statErr := os.Stat(targetPath); statErr == nil && !info.IsDir() && info.Size() > 0 {
			return written, nil
		}
		return 0, fmt.Errorf("move downloaded file %q into place: %w", fileName, err)
	}
	return written, nil
}

func normalizedDropboxPath(path string) string {
	path = norm.NFC.String(path)
	path = strings.ToLower(path)
	return norm.NFC.String(path)
}

func isDropboxPathWithin(folderPath, entryPath string) bool {
	folder := strings.TrimRight(normalizedDropboxPath(folderPath), "/")
	entry := strings.TrimRight(normalizedDropboxPath(entryPath), "/")
	if folder == "" {
		folder = "/"
	}
	if folder == "/" {
		return strings.HasPrefix(entry, "/")
	}
	return entry == folder || strings.HasPrefix(entry, folder+"/")
}

func safeLocalFilename(fileID, originalName string) string {
	digest := sha256.Sum256([]byte(fileID))
	extension := strings.ToLower(filepath.Ext(originalName))
	if !safeExtension(extension) {
		extension = ""
	}
	return hex.EncodeToString(digest[:]) + extension
}

func safeExtension(extension string) bool {
	if len(extension) < 2 || len(extension) > 16 {
		return false
	}
	for _, character := range extension[1:] {
		if !(character >= 'a' && character <= 'z') &&
			!(character >= '0' && character <= '9') {
			return false
		}
	}
	return true
}

func (s *Syncer) filesClient(ctx context.Context) (contextFilesClient, error) {
	if s.config.DropboxAppKey == "" || s.config.DropboxAppSecret == "" {
		return nil, errors.New("DROPBOX_APP_KEY and DROPBOX_APP_SECRET must be configured")
	}
	if s.config.DropboxToken == "" {
		return nil, errors.New("DROPBOX_REFRESH_TOKEN must be configured")
	}

	s.tokenMu.Lock()
	tokenSource := s.tokenSources[s.config.DropboxToken]
	if tokenSource == nil {
		refreshHTTPClient := &http.Client{Timeout: 30 * time.Second}
		tokenSource = dropboxoauth.NewCachedTokenSource(
			context.Background(),
			s.config.DropboxAppKey,
			&oauth2.Token{RefreshToken: s.config.DropboxToken},
			dropboxoauth.WithAppSecret(s.config.DropboxAppSecret),
			dropboxoauth.WithHTTPClient(refreshHTTPClient),
		)
		s.tokenSources[s.config.DropboxToken] = tokenSource
	}
	s.tokenMu.Unlock()

	apiHTTPClient := oauth2.NewClient(ctx, tokenSource)
	apiHTTPClient.Timeout = 2 * time.Minute
	client, ok := files.New(dropbox.Config{Client: apiHTTPClient}).(contextFilesClient)
	if !ok {
		return nil, errors.New("Dropbox SDK client does not support context-aware requests")
	}
	return client, nil
}
