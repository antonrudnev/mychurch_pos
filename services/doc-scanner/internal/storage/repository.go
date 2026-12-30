package storage

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"time"

	_ "github.com/jackc/pgx/v5/stdlib"
	_ "modernc.org/sqlite"
)

type Repository struct {
	db      *sql.DB
	dialect string
}

const (
	ocrProvider           = "gemini"
	missingGeminiKey      = "GEMINI_API_KEY не задан в переменных окружения"
	sqliteDialect         = "sqlite"
	postgresDialect       = "postgres"
	sqliteTimestampFormat = time.RFC3339Nano
	DocTypeProductReport  = "product_report"
	DocTypeCandleReport   = "candle_report"
)

type SyncState struct {
	ID           int64
	DocumentType string
	FolderPath   string
	Cursor       sql.NullString
}

type IncomingDocument struct {
	DocumentType string
	DropboxID    string
	ContentHash  string
	OriginalName string
	DropboxPath  string
	LocalFile    string
	FileSize     int64
	CreatedAt    time.Time
}

func (r *Repository) bind(query string) string {
	if r.dialect != postgresDialect {
		return query
	}

	var builder strings.Builder
	builder.Grow(len(query))
	placeholder := 0
	for _, character := range query {
		if character == '?' {
			placeholder++
			builder.WriteByte('$')
			builder.WriteString(strconv.Itoa(placeholder))
		} else {
			builder.WriteRune(character)
		}
	}
	return builder.String()
}

func (r *Repository) timestampArg(value time.Time) any {
	value = value.UTC()
	if r.dialect == postgresDialect {
		return value
	}
	return value.Format(sqliteTimestampFormat)
}

type OCRDocument struct {
	ID           int64
	DocumentType string
	LocalFile    string
	Owner        string
}

type CatalogItem struct {
	ID       int64
	ItemType string
	Name     string
	Handle   string
	Price    float64
}

type IncomingTransaction struct {
	ReportDate string
	ItemID     *int64
	Price      float64
	Quantity   int64
	RawName    string
	RawCounts  []byte
}

func Open(ctx context.Context, databaseURL, dbPath string) (*Repository, error) {
	var (
		db      *sql.DB
		dialect string
		err     error
	)
	if databaseURL != "" {
		dsn, dsnErr := buildPostgresDSN(databaseURL)
		if dsnErr != nil {
			return nil, dsnErr
		}
		db, err = sql.Open("pgx", dsn)
		if err != nil {
			return nil, fmt.Errorf("open PostgreSQL database: %w", err)
		}
		db.SetMaxOpenConns(5)
		db.SetMaxIdleConns(2)
		db.SetConnMaxLifetime(5 * time.Minute)
		dialect = postgresDialect
	} else {
		if dbPath == "" {
			return nil, errors.New("database path is empty")
		}
		if err := os.MkdirAll(filepath.Dir(dbPath), 0o755); err != nil {
			return nil, fmt.Errorf("create database directory: %w", err)
		}
		db, err = sql.Open("sqlite", buildDSN(dbPath))
		if err != nil {
			return nil, fmt.Errorf("open SQLite database: %w", err)
		}
		db.SetMaxOpenConns(1)
		db.SetMaxIdleConns(1)
		dialect = sqliteDialect
	}

	if err := db.PingContext(ctx); err != nil {
		_ = db.Close()
		return nil, fmt.Errorf("connect to %s database: %w", dialect, err)
	}
	return &Repository{db: db, dialect: dialect}, nil
}

func buildPostgresDSN(databaseURL string) (string, error) {
	parsedURL, err := url.Parse(databaseURL)
	if err != nil {
		return "", fmt.Errorf("parse PostgreSQL database URL: %w", err)
	}
	if parsedURL.Scheme != "postgres" && parsedURL.Scheme != "postgresql" {
		return "", fmt.Errorf("unsupported database URL scheme %q", parsedURL.Scheme)
	}
	query := parsedURL.Query()
	query.Set("default_query_exec_mode", "simple_protocol")
	parsedURL.RawQuery = query.Encode()
	return parsedURL.String(), nil
}

func (r *Repository) Close() error {
	return r.db.Close()
}

func (r *Repository) ActiveSyncStates(ctx context.Context) ([]SyncState, error) {
	rows, err := r.db.QueryContext(ctx, r.bind(`
		SELECT id, document_type, folder_path, cursor
		FROM integrations_documentsyncstate
		WHERE is_active = TRUE
		ORDER BY id
	`))
	if err != nil {
		return nil, fmt.Errorf("query active Dropbox folders: %w", err)
	}
	defer rows.Close()

	var states []SyncState
	for rows.Next() {
		var state SyncState
		if err := rows.Scan(
			&state.ID,
			&state.DocumentType,
			&state.FolderPath,
			&state.Cursor,
		); err != nil {
			return nil, fmt.Errorf("read Dropbox folder state: %w", err)
		}
		states = append(states, state)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate Dropbox folder states: %w", err)
	}
	return states, nil
}

func (r *Repository) UpdateSyncSuccess(
	ctx context.Context,
	id int64,
	cursor string,
	syncedAt time.Time,
) error {
	_, err := r.db.ExecContext(ctx, r.bind(`
		UPDATE integrations_documentsyncstate
		SET cursor = ?, last_synced_at = ?, last_error = ''
		WHERE id = ?
	`), cursor, r.timestampArg(syncedAt), id)
	if err != nil {
		return fmt.Errorf("update successful sync state %d: %w", id, err)
	}
	return nil
}

func (r *Repository) UpdateSyncError(ctx context.Context, id int64, syncErr error) error {
	_, err := r.db.ExecContext(ctx, r.bind(`
		UPDATE integrations_documentsyncstate
		SET last_error = ?
		WHERE id = ?
	`), syncErr.Error(), id)
	if err != nil {
		return fmt.Errorf("update failed sync state %d: %w", id, err)
	}
	return nil
}

func (r *Repository) InsertIncomingDocument(
	ctx context.Context,
	document IncomingDocument,
) (bool, error) {
	if document.FileSize < 0 {
		return false, fmt.Errorf("invalid file size %d", document.FileSize)
	}
	result, err := r.db.ExecContext(ctx, r.bind(`
		INSERT INTO integrations_incomingdocument (
			document_type,
			dropbox_file_id,
			content_hash,
			original_name,
			dropbox_path,
			local_file,
			file_size,
			status,
			error_message,
			created_at
		) VALUES (?, ?, ?, ?, ?, ?, ?, 'downloaded', '', ?)
		ON CONFLICT (dropbox_file_id) DO UPDATE SET
			document_type = EXCLUDED.document_type,
			content_hash = EXCLUDED.content_hash,
			original_name = EXCLUDED.original_name,
			dropbox_path = EXCLUDED.dropbox_path,
			local_file = EXCLUDED.local_file,
			file_size = EXCLUDED.file_size,
			status = 'downloaded',
			error_message = ''
		WHERE integrations_incomingdocument.content_hash <> EXCLUDED.content_hash
			AND NOT EXISTS (
				SELECT 1 FROM transactions_incomingtransaction t
				WHERE t.document_id = integrations_incomingdocument.id
					AND t.transaction_id IS NOT NULL
			)
	`),
		document.DocumentType,
		document.DropboxID,
		document.ContentHash,
		document.OriginalName,
		document.DropboxPath,
		document.LocalFile,
		document.FileSize,
		r.timestampArg(document.CreatedAt),
	)
	if err != nil {
		return false, fmt.Errorf("insert incoming document %q: %w", document.DropboxID, err)
	}
	inserted, err := result.RowsAffected()
	if err != nil {
		return false, fmt.Errorf("check incoming document insert result: %w", err)
	}
	return inserted > 0, nil
}

func (r *Repository) StoredContentHash(
	ctx context.Context,
	dropboxID string,
) (string, bool, error) {
	var contentHash string
	err := r.db.QueryRowContext(ctx, r.bind(`
		SELECT content_hash
		FROM integrations_incomingdocument
		WHERE dropbox_file_id = ?
	`), dropboxID).Scan(&contentHash)
	if errors.Is(err, sql.ErrNoRows) {
		return "", false, nil
	}
	if err != nil {
		return "", false, fmt.Errorf("read content hash for Dropbox file %q: %w", dropboxID, err)
	}
	return contentHash, true, nil
}

func (r *Repository) RecentIncomingDocuments(
	ctx context.Context,
	limit int,
) ([]IncomingDocument, error) {
	if limit <= 0 {
		return nil, fmt.Errorf("document limit must be positive, got %d", limit)
	}
	rows, err := r.db.QueryContext(ctx, r.bind(`
		SELECT document_type, dropbox_file_id, original_name, dropbox_path, local_file, file_size
		FROM integrations_incomingdocument
		ORDER BY CASE WHEN status IN ('downloaded', 'processing') THEN 0 ELSE 1 END ASC, created_at DESC
		LIMIT ?
	`), limit)
	if err != nil {
		return nil, fmt.Errorf("query recent incoming documents: %w", err)
	}
	defer rows.Close()

	var documents []IncomingDocument
	for rows.Next() {
		var document IncomingDocument
		if err := rows.Scan(
			&document.DocumentType,
			&document.DropboxID,
			&document.OriginalName,
			&document.DropboxPath,
			&document.LocalFile,
			&document.FileSize,
		); err != nil {
			return nil, fmt.Errorf("read recent incoming document: %w", err)
		}
		documents = append(documents, document)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate recent incoming documents: %w", err)
	}
	return documents, nil
}

func (r *Repository) InitializeOCRState(ctx context.Context, _ bool) error {
	tx, err := r.db.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("begin OCR state initialization: %w", err)
	}
	defer tx.Rollback()

	if _, err := tx.ExecContext(ctx, r.bind(`
		INSERT INTO integrations_ocrintegrationstate (
			provider, is_active, last_processed_at, last_error
		) VALUES (?, TRUE, NULL, '')
		ON CONFLICT (provider) DO NOTHING
	`), ocrProvider); err != nil {
		return fmt.Errorf("ensure Gemini OCR integration state: %w", err)
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("commit OCR state initialization: %w", err)
	}
	return nil
}

func (r *Repository) OCRIntegrationActive(ctx context.Context) (bool, error) {
	var active bool
	if err := r.db.QueryRowContext(ctx, r.bind(`
		SELECT is_active
		FROM integrations_ocrintegrationstate
		WHERE provider = ?
	`), ocrProvider).Scan(&active); err != nil {
		return false, fmt.Errorf("read Gemini OCR integration status: %w", err)
	}
	return active, nil
}

func (r *Repository) SetOCRIntegrationError(ctx context.Context, message string) error {
	if _, err := r.db.ExecContext(ctx, r.bind(`
		UPDATE integrations_ocrintegrationstate
		SET last_error = ?
		WHERE provider = ?
	`), message, ocrProvider); err != nil {
		return fmt.Errorf("save Gemini OCR integration error: %w", err)
	}
	return nil
}

func (r *Repository) SetMissingGeminiKeyError(ctx context.Context) error {
	return r.SetOCRIntegrationError(ctx, missingGeminiKey)
}

func (r *Repository) ClearMissingGeminiKeyError(ctx context.Context) error {
	if _, err := r.db.ExecContext(ctx, r.bind(`
		UPDATE integrations_ocrintegrationstate
		SET last_error = ''
		WHERE provider = ? AND last_error = ?
	`), ocrProvider, missingGeminiKey); err != nil {
		return fmt.Errorf("clear missing Gemini API key error: %w", err)
	}
	return nil
}

func (r *Repository) ClearOCRIntegrationError(ctx context.Context) error {
	if _, err := r.db.ExecContext(ctx, r.bind(`
		UPDATE integrations_ocrintegrationstate
		SET last_error = ''
		WHERE provider = ?
	`), ocrProvider); err != nil {
		return fmt.Errorf("clear Gemini OCR integration error: %w", err)
	}
	return nil
}

func (r *Repository) ActiveCatalog(ctx context.Context) ([]CatalogItem, error) {
	rows, err := r.db.QueryContext(ctx, `
		SELECT i.id, LOWER(it.handle) AS item_type, i.name, i.handle,
			COALESCE(CAST(i.price AS DOUBLE PRECISION), 0) AS price
		FROM directory_item i
		INNER JOIN directory_itemtype it ON i.item_type_id = it.id
		WHERE i.is_active = TRUE AND (LOWER(it.handle) = 'candle' OR it.is_product_group = TRUE)
		ORDER BY i.order_number ASC, i.name ASC
	`)
	if err != nil {
		return nil, fmt.Errorf("query active OCR catalog: %w", err)
	}
	defer rows.Close()

	var catalog []CatalogItem
	for rows.Next() {
		var item CatalogItem
		if err := rows.Scan(&item.ID, &item.ItemType, &item.Name, &item.Handle, &item.Price); err != nil {
			return nil, fmt.Errorf("read active OCR catalog item: %w", err)
		}
		catalog = append(catalog, item)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate active OCR catalog: %w", err)
	}
	return catalog, nil
}

func (r *Repository) ClaimNextOCRDocument(ctx context.Context, owner string) (*OCRDocument, error) {
	var document OCRDocument
	lockClause := ""
	if r.dialect == postgresDialect {
		lockClause = "FOR UPDATE SKIP LOCKED"
	}
	nowSQL := "datetime('now')"
	leaseUntilSQL := "datetime('now', '+5 minutes')"
	if r.dialect == postgresDialect {
		nowSQL = "CURRENT_TIMESTAMP"
		leaseUntilSQL = "CURRENT_TIMESTAMP + interval '5 minutes'"
	}
	query := fmt.Sprintf(`
		UPDATE integrations_incomingdocument
		SET status = 'processing',
			ocr_claim_owner = ?,
			ocr_claim_until = %s
		WHERE id = (
			SELECT id
			FROM integrations_incomingdocument
			WHERE status = 'downloaded'
				OR (
					status = 'processing'
					AND ocr_claim_until IS NOT NULL
					AND ocr_claim_until < %s
				)
			ORDER BY created_at ASC
			%s
			LIMIT 1
		)
		RETURNING id, document_type, local_file, ocr_claim_owner
	`, leaseUntilSQL, nowSQL, lockClause)
	err := r.db.QueryRowContext(ctx, r.bind(query), owner).Scan(
		&document.ID,
		&document.DocumentType,
		&document.LocalFile,
		&document.Owner,
	)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, fmt.Errorf("claim next downloaded document: %w", err)
	}
	return &document, nil
}

func (r *Repository) RenewOCRLease(ctx context.Context, documentID int64, owner string) (bool, error) {
	leaseUntilSQL := "datetime('now', '+5 minutes')"
	if r.dialect == postgresDialect {
		leaseUntilSQL = "CURRENT_TIMESTAMP + interval '5 minutes'"
	}
	query := fmt.Sprintf(`
		UPDATE integrations_incomingdocument
		SET ocr_claim_until = %s
		WHERE id = ? AND status = 'processing' AND ocr_claim_owner = ?
	`, leaseUntilSQL)
	result, err := r.db.ExecContext(ctx, r.bind(query), documentID, owner)
	if err != nil {
		return false, fmt.Errorf("renew OCR lease for document %d: %w", documentID, err)
	}
	affected, err := result.RowsAffected()
	if err != nil {
		return false, fmt.Errorf("read renewed OCR lease for document %d: %w", documentID, err)
	}
	return affected == 1, nil
}

func (r *Repository) RetryOCRDocument(ctx context.Context, documentID int64, owner string) error {
	result, err := r.db.ExecContext(ctx, r.bind(`
		UPDATE integrations_incomingdocument
		SET status = 'downloaded', error_message = '',
			ocr_claim_owner = NULL, ocr_claim_until = NULL
		WHERE id = ? AND status = 'processing' AND ocr_claim_owner = ?
	`), documentID, owner)
	if err != nil {
		return fmt.Errorf("return OCR document %d to queue: %w", documentID, err)
	}
	if affected, err := result.RowsAffected(); err != nil {
		return fmt.Errorf("read requeued OCR document %d: %w", documentID, err)
	} else if affected != 1 {
		return fmt.Errorf("OCR claim lost for document %d", documentID)
	}
	return nil
}

func (r *Repository) MarkOCRDocumentError(
	ctx context.Context,
	documentID int64,
	owner string,
	message string,
) error {
	result, err := r.db.ExecContext(ctx, r.bind(`
		UPDATE integrations_incomingdocument
		SET status = 'error', error_message = ?,
			ocr_claim_owner = NULL, ocr_claim_until = NULL
		WHERE id = ? AND status = 'processing' AND ocr_claim_owner = ?
	`), message, documentID, owner)
	if err != nil {
		return fmt.Errorf("mark OCR document %d as error: %w", documentID, err)
	}
	if affected, err := result.RowsAffected(); err != nil {
		return fmt.Errorf("read errored OCR document %d: %w", documentID, err)
	} else if affected != 1 {
		return fmt.Errorf("OCR claim lost for document %d", documentID)
	}
	return nil
}

func (r *Repository) MarkDocumentErrorByDropboxID(
	ctx context.Context,
	dropboxID string,
	message string,
) error {
	nowSQL := "datetime('now')"
	if r.dialect == postgresDialect {
		nowSQL = "CURRENT_TIMESTAMP"
	}
	query := fmt.Sprintf(`
		UPDATE integrations_incomingdocument
		SET status = 'error', error_message = ?
		WHERE dropbox_file_id = ?
			AND (
				status = 'downloaded'
				OR (
					status = 'processing'
					AND ocr_claim_until IS NOT NULL
					AND ocr_claim_until < %s
				)
			)
	`, nowSQL)
	if _, err := r.db.ExecContext(ctx, r.bind(query), message, dropboxID); err != nil {
		return fmt.Errorf("mark Dropbox document %q as error: %w", dropboxID, err)
	}
	return nil
}

func (r *Repository) SaveOCRTransactions(
	ctx context.Context,
	documentID int64,
	owner string,
	transactions []IncomingTransaction,
) error {
	tx, err := r.db.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("begin OCR transaction for document %d: %w", documentID, err)
	}
	defer tx.Rollback()

	if _, err := tx.ExecContext(ctx, r.bind(`
		DELETE FROM transactions_incomingtransaction
		WHERE document_id = ? AND transaction_id IS NULL
	`), documentID); err != nil {
		return fmt.Errorf("delete unposted OCR rows for document %d: %w", documentID, err)
	}

	rawCountsPlaceholder := "?"
	if r.dialect == postgresDialect {
		rawCountsPlaceholder += "::jsonb"
	}
	insertSQL := fmt.Sprintf(`
		INSERT INTO transactions_incomingtransaction (
			document_id, report_date, row_number, item_id, price, quantity,
			raw_name, raw_counts, transaction_id, processed_by_id, is_deleted, created_at
		) VALUES (?, ?, ?, ?, ?, ?, ?, %s, NULL, NULL, FALSE, ?)
	`, rawCountsPlaceholder)
	insertSQL = r.bind(insertSQL)
	for index, row := range transactions {
		var reportDate any
		if row.ReportDate != "" {
			reportDate = row.ReportDate
		}
		var itemID any
		if row.ItemID != nil {
			itemID = *row.ItemID
		}
		if _, err := tx.ExecContext(
			ctx,
			insertSQL,
			documentID,
			reportDate,
			index+1,
			itemID,
			row.Price,
			row.Quantity,
			row.RawName,
			string(row.RawCounts),
			r.timestampArg(time.Now()),
		); err != nil {
			return fmt.Errorf("insert OCR row %d for document %d: %w", index+1, documentID, err)
		}
	}
	result, err := tx.ExecContext(ctx, r.bind(`
		UPDATE integrations_incomingdocument
		SET status = 'processed', error_message = '',
			ocr_claim_owner = NULL, ocr_claim_until = NULL
		WHERE id = ? AND status = 'processing' AND ocr_claim_owner = ?
	`), documentID, owner)
	if err != nil {
		return fmt.Errorf("mark OCR document %d as processed: %w", documentID, err)
	}
	if affected, err := result.RowsAffected(); err != nil {
		return fmt.Errorf("read processed OCR document %d: %w", documentID, err)
	} else if affected != 1 {
		return fmt.Errorf("OCR claim lost for document %d", documentID)
	}
	if _, err := tx.ExecContext(ctx, r.bind(`
		UPDATE integrations_ocrintegrationstate
		SET last_processed_at = ?, last_error = ''
		WHERE provider = ?
	`), r.timestampArg(time.Now()), ocrProvider); err != nil {
		return fmt.Errorf("update Gemini OCR integration success: %w", err)
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("commit OCR transaction for document %d: %w", documentID, err)
	}
	return nil
}

func buildDSN(dbPath string) string {
	absolutePath, err := filepath.Abs(dbPath)
	if err != nil {
		absolutePath = filepath.Clean(dbPath)
	}
	path := filepath.ToSlash(absolutePath)
	if runtime.GOOS == "windows" {
		path = "/" + path
	}

	u := url.URL{Scheme: "file", Path: path}
	query := u.Query()
	query.Add("_pragma", "busy_timeout(5000)")
	query.Add("_pragma", "journal_mode(WAL)")
	u.RawQuery = query.Encode()
	return u.String()
}
