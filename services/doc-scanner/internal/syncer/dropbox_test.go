package syncer

import (
	"bytes"
	"context"
	"database/sql"
	"errors"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"doc-scanner/internal/config"
	"doc-scanner/internal/storage"
	"doc-scanner/internal/storage/testhelper"
	"github.com/dropbox/dropbox-sdk-go-unofficial/v6/dropbox/files"
	"golang.org/x/text/unicode/norm"
)

type testFilesClient struct {
	downloadArg    *files.DownloadArg
	downloadIDs    []string
	content        string
	downloadErr    error
	downloadErrors map[string]error
	contents       map[string]string
}

func (c *testFilesClient) ListFolderContext(
	context.Context,
	*files.ListFolderArg,
) (*files.ListFolderResult, error) {
	return nil, errors.New("unexpected ListFolderContext call")
}

func (c *testFilesClient) ListFolderContinueContext(
	context.Context,
	*files.ListFolderContinueArg,
) (*files.ListFolderResult, error) {
	return nil, errors.New("unexpected ListFolderContinueContext call")
}

func (c *testFilesClient) DownloadContext(
	_ context.Context,
	arg *files.DownloadArg,
) (*files.FileMetadata, io.ReadCloser, error) {
	c.downloadArg = arg
	c.downloadIDs = append(c.downloadIDs, arg.Path)
	if err := c.downloadErrors[arg.Path]; err != nil {
		return nil, nil, err
	}
	if c.downloadErr != nil {
		return nil, nil, c.downloadErr
	}
	content := c.content
	if mappedContent, ok := c.contents[arg.Path]; ok {
		content = mappedContent
	}
	return &files.FileMetadata{
		Metadata: files.Metadata{Name: filepath.Base(arg.Path)},
		Id:       arg.Path,
		Size:     uint64(len(content)),
	}, io.NopCloser(strings.NewReader(content)), nil
}

func TestDownloadUsesASCIIFileIDAndSafeDiskName(t *testing.T) {
	ctx := context.Background()
	root := t.TempDir()
	dbPath := filepath.Join(root, "db.sqlite3")
	database, err := sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	testhelper.SetupTestSchema(t, database)
	if err := database.Close(); err != nil {
		t.Fatal(err)
	}
	repository, err := storage.Open(ctx, "", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	defer repository.Close()

	const fileID = "id:0123456789abcdef"
	const originalName = "Свечная ведомость.pdf"
	content := "PDF contents"
	client := &testFilesClient{content: content}
	syncer := New(repository, config.Config{DownloadDir: root}, slog.New(slog.NewTextHandler(io.Discard, nil)))
	file := &files.FileMetadata{
		Metadata: files.Metadata{
			Name:        originalName,
			PathLower:   "/home/ведомости/свечная/" + norm.NFD.String(originalName),
			PathDisplay: "/Home/Ведомости/Свечная/" + originalName,
		},
		Id:          fileID,
		Size:        uint64(len(content)),
		ContentHash: "hash-v1",
	}

	if err := syncer.downloadFile(ctx, client, candleReport, file); err != nil {
		t.Fatal(err)
	}
	if client.downloadArg == nil || client.downloadArg.Path != fileID {
		t.Fatalf("Dropbox download path = %#v, want ASCII file ID %q", client.downloadArg, fileID)
	}
	if strings.ContainsAny(client.downloadArg.Path, "ВедомостиСвечная") {
		t.Fatalf("Dropbox API path contains non-ASCII characters: %q", client.downloadArg.Path)
	}

	localName := safeLocalFilename(fileID, originalName)
	if strings.ContainsAny(localName, "Свечнаяведомость") || !strings.HasSuffix(localName, ".pdf") {
		t.Fatalf("unsafe local filename = %q", localName)
	}
	if _, err := os.Stat(filepath.Join(root, candleReport, localName)); err != nil {
		t.Fatalf("downloaded file not found under safe local name: %v", err)
	}
	client.downloadArg = nil
	client.downloadErr = errors.New("file should not be downloaded again")
	if err := syncer.downloadFile(ctx, client, candleReport, file); err != nil {
		t.Fatalf("existing local file should be indexed without downloading: %v", err)
	}
	if client.downloadArg != nil {
		t.Fatal("Dropbox was called for a non-empty local file")
	}

	var storedName, storedPath, storedDropboxPath string
	database, err = sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	defer database.Close()
	if err := database.QueryRow(`
		SELECT original_name, local_file, dropbox_path
		FROM integrations_incomingdocument WHERE dropbox_file_id = ?
	`, fileID).Scan(&storedName, &storedPath, &storedDropboxPath); err != nil {
		t.Fatal(err)
	}
	if storedName != originalName {
		t.Fatalf("stored original name = %q, want %q", storedName, originalName)
	}
	if storedPath != filepath.ToSlash(filepath.Join("dropbox", candleReport, localName)) {
		t.Fatalf("stored local file = %q", storedPath)
	}
	if storedDropboxPath != file.PathDisplay {
		t.Fatalf("stored Dropbox display path = %q, want %q", storedDropboxPath, file.PathDisplay)
	}

	if _, err := database.Exec(`
		UPDATE integrations_incomingdocument
		SET status = 'error', error_message = 'old error'
		WHERE dropbox_file_id = ?
	`, fileID); err != nil {
		t.Fatal(err)
	}
	const updatedContent = "Updated PDF contents"
	file.ContentHash = "hash-v2"
	file.Size = uint64(len(updatedContent))
	client.content = updatedContent
	client.downloadErr = nil
	if err := syncer.downloadFile(ctx, client, candleReport, file); err != nil {
		t.Fatal(err)
	}
	updatedFile, err := os.ReadFile(filepath.Join(root, candleReport, localName))
	if err != nil {
		t.Fatal(err)
	}
	if string(updatedFile) != updatedContent {
		t.Fatalf("updated local file contents = %q, want %q", updatedFile, updatedContent)
	}
	var status, contentHash, errorMessage string
	if err := database.QueryRow(`
		SELECT status, content_hash, error_message
		FROM integrations_incomingdocument WHERE dropbox_file_id = ?
	`, fileID).Scan(&status, &contentHash, &errorMessage); err != nil {
		t.Fatal(err)
	}
	if status != "downloaded" || contentHash != "hash-v2" || errorMessage != "" {
		t.Fatalf(
			"updated document state = (%q, %q, %q), want downloaded/hash-v2/empty",
			status,
			contentHash,
			errorMessage,
		)
	}
}

func TestEnsureLocalFilesRecoversDocumentsWithoutReinserting(t *testing.T) {
	ctx := context.Background()
	root := t.TempDir()
	dbPath := filepath.Join(root, "db.sqlite3")
	database, err := sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	testhelper.SetupTestSchema(t, database)
	if err := database.Close(); err != nil {
		t.Fatal(err)
	}
	repository, err := storage.Open(ctx, "", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	defer repository.Close()

	const fileID = "id:recovery-test"
	const originalName = "report.pdf"
	const content = "recovered PDF"
	localName := safeLocalFilename(fileID, originalName)
	document := storage.IncomingDocument{
		DocumentType: productReport,
		DropboxID:    fileID,
		ContentHash:  "hash",
		OriginalName: originalName,
		DropboxPath:  "/reports/report.pdf",
		LocalFile:    filepath.ToSlash(filepath.Join("dropbox", productReport, localName)),
		FileSize:     int64(len(content)),
		CreatedAt:    time.Now().UTC(),
	}
	if inserted, err := repository.InsertIncomingDocument(ctx, document); err != nil || !inserted {
		t.Fatalf("insert document for recovery: inserted=%v error=%v", inserted, err)
	}

	client := &testFilesClient{content: content}
	syncer := New(
		repository,
		config.Config{DownloadDir: root},
		slog.New(slog.NewTextHandler(io.Discard, nil)),
	)
	if err := syncer.ensureLocalFilesWithClient(ctx, client); err != nil {
		t.Fatal(err)
	}
	if client.downloadArg == nil || client.downloadArg.Path != fileID {
		t.Fatalf("Dropbox download path = %#v, want %q", client.downloadArg, fileID)
	}
	targetPath := filepath.Join(root, productReport, localName)
	got, err := os.ReadFile(targetPath)
	if err != nil {
		t.Fatal(err)
	}
	if string(got) != content {
		t.Fatalf("recovered file content = %q, want %q", got, content)
	}

	client.downloadArg = nil
	client.downloadErr = errors.New("file should not be downloaded again")
	if err := syncer.ensureLocalFilesWithClient(ctx, client); err != nil {
		t.Fatal(err)
	}
	if client.downloadArg != nil {
		t.Fatal("Dropbox was called for an already recovered local file")
	}
	recent, err := repository.RecentIncomingDocuments(ctx, 200)
	if err != nil {
		t.Fatal(err)
	}
	if len(recent) != 1 || recent[0].DropboxID != fileID {
		t.Fatalf("incoming documents after recovery = %#v, want one record", recent)
	}
}

func TestEnsureLocalFilesDoesNotChangeProcessedDocument(t *testing.T) {
	ctx := context.Background()
	root := t.TempDir()
	dbPath := filepath.Join(root, "db.sqlite3")
	database, err := sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	testhelper.SetupTestSchema(t, database)
	if err := database.Close(); err != nil {
		t.Fatal(err)
	}
	repository, err := storage.Open(ctx, "", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	defer repository.Close()

	document := storage.IncomingDocument{
		DocumentType: productReport,
		DropboxID:    "id:processed",
		OriginalName: "processed.pdf",
		DropboxPath:  "/reports/processed.pdf",
		LocalFile: filepath.ToSlash(filepath.Join(
			"dropbox", productReport, safeLocalFilename("id:processed", "processed.pdf"),
		)),
		CreatedAt: time.Now().UTC(),
	}
	if inserted, err := repository.InsertIncomingDocument(ctx, document); err != nil || !inserted {
		t.Fatalf("insert document: inserted=%v error=%v", inserted, err)
	}
	statusDatabase, err := sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := statusDatabase.Exec(`
		UPDATE integrations_incomingdocument
		SET status = 'processed', error_message = ''
		WHERE dropbox_file_id = 'id:processed'
	`); err != nil {
		t.Fatal(err)
	}
	if err := statusDatabase.Close(); err != nil {
		t.Fatal(err)
	}

	syncer := New(
		repository,
		config.Config{DownloadDir: root},
		slog.New(slog.NewTextHandler(io.Discard, nil)),
	)
	client := &testFilesClient{downloadErrors: map[string]error{
		document.DropboxID: errors.New("request timed out"),
	}}
	if err := syncer.ensureLocalFilesWithClient(ctx, client); err != nil {
		t.Fatalf("backfill aborted for processed document: %v", err)
	}

	var status, errorMessage string
	statusDatabase, err = sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	defer statusDatabase.Close()
	if err := statusDatabase.QueryRow(`
		SELECT status, error_message
		FROM integrations_incomingdocument
		WHERE dropbox_file_id = 'id:processed'
	`).Scan(&status, &errorMessage); err != nil {
		t.Fatal(err)
	}
	if status != "processed" || errorMessage != "" {
		t.Fatalf("processed document status/error = %q/%q, want processed/empty", status, errorMessage)
	}
}

func TestEnsureLocalFilesSkipsDropboxNotFoundAndContinues(t *testing.T) {
	ctx := context.Background()
	root := t.TempDir()
	dbPath := filepath.Join(root, "db.sqlite3")
	database, err := sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	testhelper.SetupTestSchema(t, database)
	if err := database.Close(); err != nil {
		t.Fatal(err)
	}
	repository, err := storage.Open(ctx, "", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	defer repository.Close()

	missing := storage.IncomingDocument{
		DocumentType: productReport,
		DropboxID:    "id:deleted",
		OriginalName: "deleted.pdf",
		DropboxPath:  "/reports/deleted.pdf",
		LocalFile: filepath.ToSlash(filepath.Join(
			"dropbox", productReport, safeLocalFilename("id:deleted", "deleted.pdf"),
		)),
		CreatedAt: time.Now().UTC(),
	}
	existing := storage.IncomingDocument{
		DocumentType: productReport,
		DropboxID:    "id:still-exists",
		OriginalName: "current.pdf",
		DropboxPath:  "/reports/current.pdf",
		LocalFile: filepath.ToSlash(filepath.Join(
			"dropbox", productReport, safeLocalFilename("id:still-exists", "current.pdf"),
		)),
		CreatedAt: time.Now().UTC().Add(-time.Minute),
	}
	for _, document := range []storage.IncomingDocument{existing, missing} {
		if inserted, err := repository.InsertIncomingDocument(ctx, document); err != nil || !inserted {
			t.Fatalf("insert document %q: inserted=%v error=%v", document.DropboxID, inserted, err)
		}
	}

	var logOutput bytes.Buffer
	logger := slog.New(slog.NewTextHandler(&logOutput, nil))
	syncer := New(repository, config.Config{DownloadDir: root}, logger)
	client := &testFilesClient{
		content: "current PDF",
		downloadErrors: map[string]error{
			missing.DropboxID: errors.New("Dropbox API error: path/not_found/"),
		},
	}
	if err := syncer.ensureLocalFilesWithClient(ctx, client); err != nil {
		t.Fatalf("backfill returned an error for deleted Dropbox file: %v", err)
	}

	if len(client.downloadIDs) != 2 ||
		client.downloadIDs[0] != missing.DropboxID ||
		client.downloadIDs[1] != existing.DropboxID {
		t.Fatalf("downloaded Dropbox IDs = %v, want missing then existing", client.downloadIDs)
	}
	existingPath := filepath.Join(
		root,
		productReport,
		safeLocalFilename(existing.DropboxID, existing.OriginalName),
	)
	if content, err := os.ReadFile(existingPath); err != nil || string(content) != client.content {
		t.Fatalf("existing Dropbox file was not backfilled: content=%q error=%v", content, err)
	}
	if _, err := os.Stat(filepath.Join(
		root,
		productReport,
		safeLocalFilename(missing.DropboxID, missing.OriginalName),
	)); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("deleted Dropbox file unexpectedly exists locally: %v", err)
	}
	var missingStatus, missingError string
	statusDatabase, err := sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	defer statusDatabase.Close()
	if err := statusDatabase.QueryRow(`
		SELECT status, error_message
		FROM integrations_incomingdocument
		WHERE dropbox_file_id = ?
	`, missing.DropboxID).Scan(&missingStatus, &missingError); err != nil {
		t.Fatal(err)
	}
	if missingStatus != "error" || !strings.Contains(missingError, "path/not_found") {
		t.Fatalf("missing document status/error = %q/%q, want error containing path/not_found", missingStatus, missingError)
	}
	for _, expected := range []string{
		"Skipped unavailable Dropbox file during local backfill",
		"dropbox_file_id=id:deleted",
		"original_name=deleted.pdf",
		"path/not_found",
	} {
		if !strings.Contains(logOutput.String(), expected) {
			t.Errorf("warning log %q does not contain %q", logOutput.String(), expected)
		}
	}

	client = &testFilesClient{
		downloadErrors: map[string]error{
			missing.DropboxID: errors.New("request timed out"),
		},
	}
	if err := syncer.ensureLocalFilesWithClient(ctx, client); err != nil {
		t.Fatalf("non-not-found download error aborted backfill: %v", err)
	}
	if len(client.downloadIDs) == 0 ||
		client.downloadIDs[0] != missing.DropboxID {
		t.Fatalf("download IDs after timeout = %v, want missing document to be retried", client.downloadIDs)
	}
}

func TestDropboxPathNormalizationMatchesNFCAndNFD(t *testing.T) {
	folderNFC := "/Home/Ведомости/Свечная"
	folderNFD := norm.NFD.String(folderNFC)
	entryNFD := norm.NFD.String(folderNFC + "/отчет.pdf")

	if normalizedDropboxPath(folderNFC) != normalizedDropboxPath(folderNFD) {
		t.Fatal("NFC and NFD folder paths normalized differently")
	}
	if !isDropboxPathWithin(folderNFC, entryNFD) {
		t.Fatal("NFD file path was not recognized inside NFC folder")
	}
	if isDropboxPathWithin(folderNFC, "/Home/Ведомости/Свечная-Архив/file.pdf") {
		t.Fatal("sibling path was incorrectly treated as a child")
	}
}

func TestSyncFolderPersistsAndReturnsErrors(t *testing.T) {
	ctx := context.Background()
	dbPath := filepath.Join(t.TempDir(), "sync-state.sqlite3")
	database, err := sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	testhelper.SetupTestSchema(t, database)
	_, err = database.Exec(`
		INSERT INTO integrations_documentsyncstate (id, document_type, folder_path)
		VALUES (1, 'product_report', '/Home/Ведомости/Товарная');
	`)
	if err != nil {
		t.Fatal(err)
	}
	if err := database.Close(); err != nil {
		t.Fatal(err)
	}
	repository, err := storage.Open(ctx, "", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	defer repository.Close()

	syncer := New(repository, config.Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)))
	state := storage.SyncState{
		ID:           1,
		DocumentType: productReport,
		FolderPath:   "/Home/Ведомости/Товарная",
	}
	if err := syncer.syncFolder(ctx, state); err == nil {
		t.Fatal("expected folder synchronization error")
	}

	database, err = sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	defer database.Close()
	var lastError string
	if err := database.QueryRow(
		"SELECT last_error FROM integrations_documentsyncstate WHERE id = 1",
	).Scan(&lastError); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(lastError, "DROPBOX_APP_KEY") {
		t.Fatalf("stored sync error = %q", lastError)
	}
}
