package storage

import (
	"context"
	"database/sql"
	"net/url"
	"path/filepath"
	"testing"
	"time"

	"doc-scanner/internal/storage/testhelper"
)

func TestRecentIncomingDocumentsPrioritizesOCRQueueStatuses(t *testing.T) {
	ctx := context.Background()
	repository, err := Open(ctx, "", filepath.Join(t.TempDir(), "priority.sqlite3"))
	if err != nil {
		t.Fatal(err)
	}
	defer repository.Close()
	testhelper.SetupTestSchema(t, repository.db)

	_, err = repository.db.Exec(`
		INSERT INTO integrations_incomingdocument
			(id, document_type, dropbox_file_id, original_name, dropbox_path, local_file, status, created_at)
		VALUES
			(1, 'product_report', 'id:processed', 'processed.pdf', '/processed.pdf', 'processed.pdf', 'processed', '2026-12-12 12:00:00'),
			(2, 'product_report', 'id:downloaded', 'downloaded.pdf', '/downloaded.pdf', 'downloaded.pdf', 'downloaded', '2026-12-10 12:00:00'),
			(3, 'product_report', 'id:processing', 'processing.pdf', '/processing.pdf', 'processing.pdf', 'processing', '2026-12-09 12:00:00');
	`)
	if err != nil {
		t.Fatal(err)
	}

	recent, err := repository.RecentIncomingDocuments(ctx, 2)
	if err != nil {
		t.Fatal(err)
	}
	if len(recent) != 2 ||
		recent[0].DropboxID != "id:downloaded" ||
		recent[1].DropboxID != "id:processing" {
		t.Fatalf("recent incoming documents = %#v, want downloaded then processing", recent)
	}
}

func TestMarkDocumentErrorByDropboxIDPreservesRecognizedDocuments(t *testing.T) {
	ctx := context.Background()
	repository, err := Open(ctx, "", filepath.Join(t.TempDir(), "mark-error.sqlite3"))
	if err != nil {
		t.Fatal(err)
	}

	defer repository.Close()
	testhelper.SetupTestSchema(t, repository.db)

	_, err = repository.db.Exec(`
		INSERT INTO integrations_incomingdocument
			(id, document_type, dropbox_file_id, original_name, dropbox_path, local_file, status, created_at)
		VALUES
			(1, 'product_report', 'id:downloaded', 'downloaded.pdf', '/downloaded.pdf', 'downloaded.pdf', 'downloaded', '2026-12-12 12:00:00'),
			(2, 'product_report', 'id:processing', 'processing.pdf', '/processing.pdf', 'processing.pdf', 'processing', '2026-12-12 11:00:00'),
			(3, 'product_report', 'id:processed', 'processed.pdf', '/processed.pdf', 'processed.pdf', 'processed', '2026-12-12 10:00:00');
	`)
	if err != nil {
		t.Fatal(err)
	}

	for _, dropboxID := range []string{"id:downloaded", "id:processing", "id:processed"} {
		if err := repository.MarkDocumentErrorByDropboxID(ctx, dropboxID, "Dropbox download failed"); err != nil {
			t.Fatalf("mark %q error: %v", dropboxID, err)
		}
	}

	rows := map[string]string{}
	dbRows, err := repository.db.Query(`
		SELECT dropbox_file_id, status
		FROM integrations_incomingdocument
	`)
	if err != nil {
		t.Fatal(err)
	}
	defer dbRows.Close()
	for dbRows.Next() {
		var dropboxID, status string
		if err := dbRows.Scan(&dropboxID, &status); err != nil {
			t.Fatal(err)
		}
		rows[dropboxID] = status
	}
	if rows["id:downloaded"] != "error" || rows["id:processing"] != "processing" || rows["id:processed"] != "processed" {
		t.Fatalf("document statuses = %#v", rows)
	}
}

func TestExpiredOCRLeaseCanBeClaimedByNewOwner(t *testing.T) {
	ctx := context.Background()
	repository, err := Open(ctx, "", filepath.Join(t.TempDir(), "lease.sqlite3"))
	if err != nil {
		t.Fatal(err)
	}
	defer repository.Close()
	testhelper.SetupTestSchema(t, repository.db)
	_, err = repository.db.Exec(`
		INSERT INTO integrations_incomingdocument
			(id, document_type, dropbox_file_id, original_name, dropbox_path, local_file,
				status, ocr_claim_owner, ocr_claim_until, created_at)
		VALUES
			(1, 'product_report', 'id:expired', 'expired.pdf', '/expired.pdf', 'expired.pdf',
				'processing', 'old-owner', '2000-01-01 00:00:00', '2026-01-01'),
			(2, 'product_report', 'id:live', 'live.pdf', '/live.pdf', 'live.pdf',
				'processing', 'live-owner', '2099-01-01 00:00:00', '2026-01-02'),
			(3, 'product_report', 'id:downloaded', 'downloaded.pdf', '/downloaded.pdf',
				'downloaded.pdf', 'downloaded', NULL, NULL, '2026-01-03');
	`)
	if err != nil {
		t.Fatal(err)
	}

	expired, err := repository.ClaimNextOCRDocument(ctx, "new-owner")
	if err != nil {
		t.Fatal(err)
	}
	if expired == nil || expired.ID != 1 || expired.Owner != "new-owner" {
		t.Fatalf("expired lease claim = %#v", expired)
	}
	downloaded, err := repository.ClaimNextOCRDocument(ctx, "next-owner")
	if err != nil {
		t.Fatal(err)
	}
	if downloaded == nil || downloaded.ID != 3 || downloaded.Owner != "next-owner" {
		t.Fatalf("downloaded claim = %#v", downloaded)
	}
	if renewed, err := repository.RenewOCRLease(ctx, 1, "old-owner"); err != nil {
		t.Fatal(err)
	} else if renewed {
		t.Fatal("old owner renewed a reclaimed lease")
	}
	if renewed, err := repository.RenewOCRLease(ctx, 1, "new-owner"); err != nil {
		t.Fatal(err)
	} else if !renewed {
		t.Fatal("new owner could not renew its lease")
	}
	if err := repository.RetryOCRDocument(ctx, 1, "old-owner"); err == nil {
		t.Fatal("old owner requeued a reclaimed document")
	}
	if err := repository.RetryOCRDocument(ctx, 1, "new-owner"); err != nil {
		t.Fatal(err)
	}
	var status string
	if err := repository.db.QueryRow(
		"SELECT status FROM integrations_incomingdocument WHERE id = 1",
	).Scan(&status); err != nil {
		t.Fatal(err)
	}
	if status != "downloaded" {
		t.Fatalf("requeued status = %q, want downloaded", status)
	}
}

func TestRepositoryQueriesAndInsertsIdempotently(t *testing.T) {
	ctx := context.Background()
	repository, err := Open(ctx, "", filepath.Join(t.TempDir(), "shared.sqlite3"))
	if err != nil {
		t.Fatal(err)
	}

	testOCR := func(t *testing.T) {
		ctx := context.Background()
		repository, err := Open(ctx, "", filepath.Join(t.TempDir(), "ocr.sqlite3"))
		if err != nil {
			t.Fatal(err)
		}
		defer repository.Close()

		testhelper.SetupTestSchema(t, repository.db)
		_, err = repository.db.Exec(`
			INSERT INTO integrations_incomingdocument
				(id, document_type, dropbox_file_id, original_name, dropbox_path, local_file, status, created_at)
			VALUES
				(1, 'product_report', 'id:1', 'report.pdf', '/report.pdf', 'dropbox/report.pdf', 'downloaded', '2026-10-30'),
				(2, 'candle_report', 'id:2', 'candles.pdf', '/candles.pdf', 'dropbox/candles.pdf', 'downloaded', '2026-10-31'),
				(3, 'product_report', 'id:3', 'interrupted.pdf', '/interrupted.pdf', 'dropbox/interrupted.pdf', 'processing', '2026-11-01');
		`)
		if err != nil {
			t.Fatal(err)
		}
		var staleStatus string
		if err := repository.InitializeOCRState(ctx, false); err != nil {
			t.Fatal(err)
		}
		if err := repository.db.QueryRow(
			"SELECT status FROM integrations_incomingdocument WHERE id = 3",
		).Scan(&staleStatus); err != nil {
			t.Fatal(err)
		}
		if staleStatus != "processing" {
			t.Fatalf("disabled OCR reset document status to %q, want processing", staleStatus)
		}
		if err := repository.InitializeOCRState(ctx, true); err != nil {
			t.Fatal(err)
		}
		var active int
		if err := repository.db.QueryRow(`
			SELECT is_active FROM integrations_ocrintegrationstate WHERE provider = 'gemini'
		`).Scan(&active); err != nil {
			t.Fatal(err)
		}
		if active != 1 {
			t.Fatalf("new OCR integration active = %d, want 1", active)
		}
		if err := repository.db.QueryRow(
			"SELECT status FROM integrations_incomingdocument WHERE id = 3",
		).Scan(&staleStatus); err != nil {
			t.Fatal(err)
		}
		if staleStatus != "processing" {
			t.Fatalf("startup reset document status = %q, want processing", staleStatus)
		}
		if err := repository.SetMissingGeminiKeyError(ctx); err != nil {
			t.Fatal(err)
		}
		if err := repository.ClearMissingGeminiKeyError(ctx); err != nil {
			t.Fatal(err)
		}
		var lastError string
		if err := repository.db.QueryRow(`
			SELECT last_error FROM integrations_ocrintegrationstate WHERE provider = 'gemini'
		`).Scan(&lastError); err != nil {
			t.Fatal(err)
		}
		if lastError != "" {
			t.Fatalf("missing key error after clearing = %q, want empty", lastError)
		}
		if _, err := repository.db.Exec(`
			UPDATE integrations_ocrintegrationstate SET is_active = 0 WHERE provider = 'gemini'
		`); err != nil {
			t.Fatal(err)
		}
		isActive, err := repository.OCRIntegrationActive(ctx)
		if err != nil {
			t.Fatal(err)
		}
		if isActive {
			t.Fatal("OCR integration should be inactive")
		}
		if _, err := repository.db.Exec(`
			UPDATE integrations_ocrintegrationstate SET is_active = 1, last_error = 'old error'
			WHERE provider = 'gemini'
		`); err != nil {
			t.Fatal(err)
		}

		document, err := repository.ClaimNextOCRDocument(ctx, "test-owner")
		if err != nil {
			t.Fatal(err)
		}
		if document == nil || document.ID != 1 || document.DocumentType != "product_report" {
			t.Fatalf("claimed document = %#v", document)
		}
		itemID := int64(7)
		err = repository.SaveOCRTransactions(ctx, document.ID, document.Owner, []IncomingTransaction{
			{
				ReportDate: "2026-10-30",
				ItemID:     &itemID,
				Price:      40,
				Quantity:   5,
				RawName:    "0123",
				RawCounts:  []byte(`[1,1,1,2]`),
			},
			{
				Price:     20,
				Quantity:  1,
				RawName:   "",
				RawCounts: []byte(`[1]`),
			},
		})
		if err != nil {
			t.Fatal(err)
		}
		var lastProcessedAt sql.NullString
		if err := repository.db.QueryRow(`
			SELECT last_processed_at, last_error
			FROM integrations_ocrintegrationstate WHERE provider = 'gemini'
		`).Scan(&lastProcessedAt, &lastError); err != nil {
			t.Fatal(err)
		}
		if !lastProcessedAt.Valid || lastError != "" {
			t.Fatalf("successful OCR state = (%v, %q)", lastProcessedAt, lastError)
		}

		var status string
		if err := repository.db.QueryRow(
			"SELECT status, error_message FROM integrations_incomingdocument WHERE id = 1",
		).Scan(&status, &lastError); err != nil {
			t.Fatal(err)
		}
		if status != "processed" || lastError != "" {
			t.Fatalf("document status/error = %q/%q, want processed/empty", status, lastError)
		}
		rows, err := repository.db.Query(`
			SELECT row_number, item_id, CAST(report_date AS TEXT), raw_name, raw_counts, transaction_id,
				processed_by_id, is_deleted, created_at
			FROM transactions_incomingtransaction
			WHERE document_id = 1
			ORDER BY row_number
		`)
		if err != nil {
			t.Fatal(err)
		}
		defer rows.Close()
		var count int
		for rows.Next() {
			var rowNumber, isDeleted int
			var rowItemID, transactionID, processedByID sql.NullInt64
			var reportDate, rawName, rawCounts, createdAt sql.NullString
			if err := rows.Scan(
				&rowNumber, &rowItemID, &reportDate, &rawName, &rawCounts, &transactionID,
				&processedByID, &isDeleted, &createdAt,
			); err != nil {
				t.Fatal(err)
			}
			count++
			if rowNumber != count || !createdAt.Valid || isDeleted != 0 ||
				transactionID.Valid || processedByID.Valid {
				t.Fatalf("persisted row metadata is invalid: row=%d created=%v", rowNumber, createdAt)
			}
			if count == 1 && (!rowItemID.Valid || rowItemID.Int64 != itemID ||
				reportDate.String != "2026-10-30" || rawCounts.String != `[1,1,1,2]`) {
				t.Fatalf("first persisted row is invalid: item=%v date=%v raw_counts=%v",
					rowItemID, reportDate, rawCounts)
			}
			if count == 2 && (!rawName.Valid || rawName.String != "" || rowItemID.Valid || reportDate.Valid) {
				t.Fatalf("nullable fields/empty raw_name are invalid: raw_name=%v item=%v date=%v",
					rawName, rowItemID, reportDate)
			}
		}
		if err := rows.Err(); err != nil {
			t.Fatal(err)
		}
		if count != 2 {
			t.Fatalf("persisted row count = %d, want 2", count)
		}

		next, err := repository.ClaimNextOCRDocument(ctx, "test-owner")
		if err != nil {
			t.Fatal(err)
		}
		if next == nil || next.ID != 2 {
			t.Fatalf("next claimed document = %#v, want ID 2", next)
		}
		if err := repository.SetOCRIntegrationError(ctx, "quota exceeded"); err != nil {
			t.Fatal(err)
		}
		if err := repository.RetryOCRDocument(ctx, 2, next.Owner); err != nil {
			t.Fatal(err)
		}
		if err := repository.db.QueryRow(
			"SELECT status, error_message FROM integrations_incomingdocument WHERE id = 2",
		).Scan(&status, &lastError); err != nil {
			t.Fatal(err)
		}
		if status != "downloaded" || lastError != "" {
			t.Fatalf("retryable document status/error = %q/%q", status, lastError)
		}
		next, err = repository.ClaimNextOCRDocument(ctx, "test-owner")
		if err != nil {
			t.Fatal(err)
		}
		if next == nil || next.ID != 2 {
			t.Fatalf("reclaimed document = %#v, want ID 2", next)
		}
		_, err = repository.db.Exec(`
			CREATE TRIGGER reject_second_ocr_row
			BEFORE INSERT ON transactions_incomingtransaction
			WHEN NEW.row_number = 2
			BEGIN
				SELECT RAISE(ABORT, 'test insert failure');
			END;
			UPDATE integrations_incomingdocument SET status = 'processing' WHERE id = 2;
		`)
		if err != nil {
			t.Fatal(err)
		}
		if err := repository.SaveOCRTransactions(ctx, 2, next.Owner, []IncomingTransaction{
			{Price: 1, Quantity: 1, RawCounts: []byte(`[1]`)},
			{Price: 1, Quantity: 1, RawCounts: []byte(`[1]`)},
		}); err == nil {
			t.Fatal("expected second-row insert to fail")
		}
		var persistedCount int
		if err := repository.db.QueryRow(
			"SELECT COUNT(*) FROM transactions_incomingtransaction WHERE document_id = 2",
		).Scan(&persistedCount); err != nil {
			t.Fatal(err)
		}
		if persistedCount != 0 {
			t.Fatalf("rows persisted after failed transaction = %d, want 0", persistedCount)
		}
		if err := repository.MarkOCRDocumentError(ctx, 2, next.Owner, "invalid response"); err != nil {
			t.Fatal(err)
		}
		if err := repository.db.QueryRow(
			"SELECT status, error_message FROM integrations_incomingdocument WHERE id = 2",
		).Scan(&status, &lastError); err != nil {
			t.Fatal(err)
		}
		if status != "error" || lastError != "invalid response" {
			t.Fatalf("failed document status/error = %q/%q", status, lastError)
		}
	}
	defer repository.Close()
	if got := repository.db.Stats().MaxOpenConnections; got != 1 {
		t.Fatalf("maximum open connections = %d, want 1", got)
	}

	testhelper.SetupTestSchema(t, repository.db)
	_, err = repository.db.Exec(`
		INSERT INTO integrations_documentsyncstate (
			id, document_type, folder_path, is_active, cursor, last_error
		) VALUES
			(1, 'product_report', '/products', 1, NULL, ''),
			(2, 'candle_report', '/candles', 0, NULL, '');
	`)
	if err != nil {
		t.Fatal(err)
	}

	states, err := repository.ActiveSyncStates(ctx)
	if err != nil {
		t.Fatal(err)
	}
	if len(states) != 1 || states[0].ID != 1 || states[0].FolderPath != "/products" {
		t.Fatalf("active states = %#v, want only the active product folder", states)
	}

	document := IncomingDocument{
		DocumentType: "product_report",
		DropboxID:    "id:one",
		ContentHash:  "hash",
		OriginalName: "report.csv",
		DropboxPath:  "/products/report.csv",
		LocalFile:    "dropbox/product_report/report.csv",
		FileSize:     12,
		CreatedAt:    time.Date(2026, 11, 20, 20, 0, 0, 0, time.UTC),
	}
	inserted, err := repository.InsertIncomingDocument(ctx, document)
	if err != nil {
		t.Fatal(err)
	}
	if !inserted {
		t.Fatal("first insert was ignored")
	}
	recent, err := repository.RecentIncomingDocuments(ctx, 1)
	if err != nil {
		t.Fatal(err)
	}
	if len(recent) != 1 || recent[0].DropboxID != document.DropboxID ||
		recent[0].LocalFile != document.LocalFile || recent[0].FileSize != document.FileSize {
		t.Fatalf("recent incoming documents = %#v", recent)
	}
	if _, err := repository.RecentIncomingDocuments(ctx, 0); err == nil {
		t.Fatal("expected non-positive recent document limit to fail")
	}
	inserted, err = repository.InsertIncomingDocument(ctx, document)
	if err != nil {
		t.Fatal(err)
	}
	if inserted {
		t.Fatal("duplicate insert was not ignored")
	}

	if err := repository.UpdateSyncSuccess(ctx, 1, "next-cursor", document.CreatedAt); err != nil {
		t.Fatal(err)
	}
	var cursor, lastSyncedAt, lastError string
	if err := repository.db.QueryRow(`
		SELECT cursor, last_synced_at, last_error
		FROM integrations_documentsyncstate WHERE id = 1
	`).Scan(&cursor, &lastSyncedAt, &lastError); err != nil {
		t.Fatal(err)
	}
	if cursor != "next-cursor" || lastError != "" {
		t.Fatalf("successful sync state = (%q, %q)", cursor, lastError)
	}
	parsedTime, err := time.Parse(time.RFC3339Nano, lastSyncedAt)
	if err != nil || !parsedTime.Equal(document.CreatedAt) {
		t.Fatalf("last_synced_at = %q, error = %v", lastSyncedAt, err)
	}

	syncErr := sql.ErrNoRows
	if err := repository.UpdateSyncError(ctx, 1, syncErr); err != nil {
		t.Fatal(err)
	}
	if err := repository.db.QueryRow(
		"SELECT cursor, last_error FROM integrations_documentsyncstate WHERE id = 1",
	).Scan(&cursor, &lastError); err != nil {
		t.Fatal(err)
	}
	if cursor != "next-cursor" || lastError != syncErr.Error() {
		t.Fatalf("failed sync state = (%q, %q)", cursor, lastError)
	}
	t.Run("OCRDocumentClaimAndSaveArePersisted", testOCR)
}

func TestPostgresBindUsesNumberedPlaceholders(t *testing.T) {
	repository := Repository{dialect: postgresDialect}
	got := repository.bind(
		"INSERT INTO sample (first, second, raw_counts) VALUES (?, ?, ?::jsonb)",
	)
	const want = "INSERT INTO sample (first, second, raw_counts) VALUES ($1, $2, $3::jsonb)"
	if got != want {
		t.Fatalf("bound query = %q, want %q", got, want)
	}
}

func TestPostgresDSNUsesSimpleProtocol(t *testing.T) {
	dsn, err := buildPostgresDSN(
		"postgresql://user:password@localhost:6543/shared?sslmode=require",
	)
	if err != nil {
		t.Fatal(err)
	}
	parsedURL, err := url.Parse(dsn)
	if err != nil {
		t.Fatal(err)
	}
	if parsedURL.Query().Get("default_query_exec_mode") != "simple_protocol" {
		t.Fatalf("query execution mode = %q, want simple_protocol",
			parsedURL.Query().Get("default_query_exec_mode"))
	}
	if parsedURL.Query().Get("sslmode") != "require" {
		t.Fatalf("sslmode = %q, want require", parsedURL.Query().Get("sslmode"))
	}
}

func TestActiveCatalogQuerySupportsSQLiteBooleanAndPriceTypes(t *testing.T) {
	ctx := context.Background()
	repository, err := Open(ctx, "", filepath.Join(t.TempDir(), "catalog.sqlite3"))
	if err != nil {
		t.Fatal(err)
	}
	defer repository.Close()

	testhelper.SetupTestSchema(t, repository.db)
	_, err = repository.db.Exec(`
		INSERT INTO directory_itemtype (id, name, handle, is_product_group)
		VALUES (1, 'Goods', 'goods', TRUE), (2, 'Candles', 'candle', FALSE);
		INSERT INTO directory_item (id, item_type_id, name, handle, price, is_active, order_number)
		VALUES (1, 1, 'Product', 'product', 12.5, TRUE, 1),
			(2, 2, 'Candle', 'candle', NULL, TRUE, 2),
			(3, 1, 'Inactive', 'inactive', 5, FALSE, 3);
	`)
	if err != nil {
		t.Fatal(err)
	}

	items, err := repository.ActiveCatalog(ctx)
	if err != nil {
		t.Fatal(err)
	}
	if len(items) != 2 || items[0].Price != 12.5 || items[1].Price != 0 {
		t.Fatalf("active catalog = %#v, want product and zero-priced candle", items)
	}
}

func TestInsertIncomingDocumentUpdatesContentOnlyBeforePosting(t *testing.T) {
	ctx := context.Background()
	repository, err := Open(ctx, "", filepath.Join(t.TempDir(), "upsert.sqlite3"))
	if err != nil {
		t.Fatal(err)
	}
	defer repository.Close()

	testhelper.SetupTestSchema(t, repository.db)

	document := IncomingDocument{
		DocumentType: "product_report",
		DropboxID:    "id:hash-update",
		ContentHash:  "hash-v1",
		OriginalName: "report-v1.pdf",
		DropboxPath:  "/reports/report-v1.pdf",
		LocalFile:    "dropbox/product_report/report.pdf",
		FileSize:     100,
		CreatedAt:    time.Now().UTC(),
	}
	inserted, err := repository.InsertIncomingDocument(ctx, document)
	if err != nil || !inserted {
		t.Fatalf("initial insert: inserted=%v error=%v", inserted, err)
	}
	if hash, exists, err := repository.StoredContentHash(ctx, document.DropboxID); err != nil ||
		!exists || hash != "hash-v1" {
		t.Fatalf("stored hash = (%q, %v, %v), want (hash-v1, true, nil)", hash, exists, err)
	}
	if hash, exists, err := repository.StoredContentHash(ctx, "missing"); err != nil ||
		exists || hash != "" {
		t.Fatalf("missing stored hash = (%q, %v, %v), want empty/false/nil", hash, exists, err)
	}

	if _, err := repository.db.Exec(`
		UPDATE integrations_incomingdocument
		SET status = 'error', error_message = 'old error'
		WHERE dropbox_file_id = ?
	`, document.DropboxID); err != nil {
		t.Fatal(err)
	}
	document.ContentHash = "hash-v2"
	document.OriginalName = "report-v2.pdf"
	document.DropboxPath = "/reports/report-v2.pdf"
	document.FileSize = 200
	inserted, err = repository.InsertIncomingDocument(ctx, document)
	if err != nil || !inserted {
		t.Fatalf("changed hash update: inserted=%v error=%v", inserted, err)
	}
	checkDocument := func(wantHash, wantName, wantPath, wantStatus, wantError string, wantSize int64) {
		t.Helper()
		var gotHash, gotName, gotPath, gotStatus, gotError string
		var gotSize int64
		if err := repository.db.QueryRow(`
			SELECT content_hash, original_name, dropbox_path, status, error_message, file_size
			FROM integrations_incomingdocument WHERE dropbox_file_id = ?
		`, document.DropboxID).Scan(
			&gotHash, &gotName, &gotPath, &gotStatus, &gotError, &gotSize,
		); err != nil {
			t.Fatal(err)
		}
		if gotHash != wantHash || gotName != wantName || gotPath != wantPath ||
			gotStatus != wantStatus || gotError != wantError || gotSize != wantSize {
			t.Fatalf(
				"stored document = (%q, %q, %q, %q, %q, %d)",
				gotHash, gotName, gotPath, gotStatus, gotError, gotSize,
			)
		}
	}
	checkDocument("hash-v2", "report-v2.pdf", "/reports/report-v2.pdf", "downloaded", "", 200)

	if _, err := repository.db.Exec(`
		INSERT INTO transactions_incomingtransaction (
			document_id, price, quantity, transaction_id, created_at
		)
		SELECT id, 1, 1, 42, '2026-01-01'
		FROM integrations_incomingdocument WHERE dropbox_file_id = ?
	`, document.DropboxID); err != nil {
		t.Fatal(err)
	}
	if _, err := repository.db.Exec(`
		UPDATE integrations_incomingdocument
		SET status = 'error', error_message = 'posted document state'
		WHERE dropbox_file_id = ?
	`, document.DropboxID); err != nil {
		t.Fatal(err)
	}
	document.ContentHash = "hash-v3"
	document.OriginalName = "report-v3.pdf"
	document.DropboxPath = "/reports/report-v3.pdf"
	document.FileSize = 300
	inserted, err = repository.InsertIncomingDocument(ctx, document)
	if err != nil {
		t.Fatal(err)
	}
	if inserted {
		t.Fatal("changed content was updated after the document had a posted transaction")
	}
	checkDocument(
		"hash-v2",
		"report-v2.pdf",
		"/reports/report-v2.pdf",
		"error",
		"posted document state",
		200,
	)
}

func TestSaveOCRTransactionsReplacesOnlyUnpostedRows(t *testing.T) {
	ctx := context.Background()
	repository, err := Open(ctx, "", filepath.Join(t.TempDir(), "replace-rows.sqlite3"))
	if err != nil {
		t.Fatal(err)
	}
	defer repository.Close()

	testhelper.SetupTestSchema(t, repository.db)
	_, err = repository.db.Exec(`
		INSERT INTO integrations_incomingdocument
			(id, document_type, dropbox_file_id, original_name, dropbox_path, local_file, status,
				ocr_claim_owner, ocr_claim_until, created_at)
		VALUES (9, 'product_report', 'id:replace-rows', 'report.pdf', '/report.pdf', 'report.pdf',
			'processing', 'test-owner', '2099-12-30 00:00:00', '2026-01-01');
		INSERT INTO integrations_ocrintegrationstate (provider) VALUES ('gemini');
	`)
	if err != nil {
		t.Fatal(err)
	}

	initialRows := []IncomingTransaction{
		{Price: 10, Quantity: 1, RawName: "posted-original", RawCounts: []byte(`[1]`)},
		{Price: 20, Quantity: 2, RawName: "old-pending", RawCounts: []byte(`[2]`)},
	}
	if err := repository.SaveOCRTransactions(ctx, 9, "test-owner", initialRows); err != nil {
		t.Fatal(err)
	}
	if _, err := repository.db.Exec(`
		UPDATE transactions_incomingtransaction
		SET transaction_id = 123
		WHERE document_id = 9 AND row_number = 1
	`); err != nil {
		t.Fatal(err)
	}
	if _, err := repository.db.Exec(`
		UPDATE integrations_incomingdocument
		SET status = 'processing', ocr_claim_owner = 'test-owner',
			ocr_claim_until = '2099-12-30 00:00:00'
		WHERE id = 9
	`); err != nil {
		t.Fatal(err)
	}

	replacement := []IncomingTransaction{
		{Price: 30, Quantity: 3, RawName: "new-pending", RawCounts: []byte(`[3]`)},
	}
	if err := repository.SaveOCRTransactions(ctx, 9, "test-owner", replacement); err != nil {
		t.Fatal(err)
	}

	rows, err := repository.db.Query(`
		SELECT raw_name, transaction_id, price, quantity
		FROM transactions_incomingtransaction
		WHERE document_id = 9
		ORDER BY id
	`)
	if err != nil {
		t.Fatal(err)
	}
	defer rows.Close()
	type savedRow struct {
		rawName       string
		transactionID sql.NullInt64
		price         float64
		quantity      int64
	}
	var saved []savedRow
	for rows.Next() {
		var row savedRow
		if err := rows.Scan(&row.rawName, &row.transactionID, &row.price, &row.quantity); err != nil {
			t.Fatal(err)
		}
		saved = append(saved, row)
	}
	if err := rows.Err(); err != nil {
		t.Fatal(err)
	}
	if len(saved) != 2 {
		t.Fatalf("saved rows = %d, want posted + replacement", len(saved))
	}
	if saved[0].rawName != "posted-original" || !saved[0].transactionID.Valid ||
		saved[0].transactionID.Int64 != 123 {
		t.Fatalf("posted row was not preserved: %#v", saved[0])
	}
	if saved[1].rawName != "new-pending" || saved[1].transactionID.Valid ||
		saved[1].price != 30 || saved[1].quantity != 3 {
		t.Fatalf("pending row was not replaced: %#v", saved[1])
	}
}
