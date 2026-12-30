package ocr

import (
	"bytes"
	"context"
	"database/sql"
	"errors"
	"image"
	"image/color"
	"image/png"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"doc-scanner/internal/parsers"
	"doc-scanner/internal/storage"
	"doc-scanner/internal/storage/testhelper"
	"google.golang.org/genai"
)

type mockModelClient struct {
	response      *genai.GenerateContentResponse
	err           error
	calls         int
	model         string
	requestHasTTL bool
}

func (m *mockModelClient) GenerateContent(
	ctx context.Context,
	model string,
	_ []*genai.Content,
	_ *genai.GenerateContentConfig,
) (*genai.GenerateContentResponse, error) {
	m.calls++
	m.model = model
	_, m.requestHasTTL = ctx.Deadline()
	return m.response, m.err
}

func TestProcessSavesTransactionsFromValidImage(t *testing.T) {
	model := &mockModelClient{response: modelResponse(`{
		"report_date":"2026-12-07",
		"rows":[{"raw_name":"Item","counts":[2],"price":12.5}]
	}`)}
	worker, database, document := newOCRTestWorker(t, ".png", validPNG(t), model)

	if err := worker.process(context.Background(), document); err != nil {
		t.Fatal(err)
	}
	if model.calls != 1 || model.model != geminiModel || !model.requestHasTTL {
		t.Fatalf(
			"Gemini call = calls:%d model:%q deadline:%v",
			model.calls,
			model.model,
			model.requestHasTTL,
		)
	}

	var status string
	if err := database.QueryRow(
		"SELECT status FROM integrations_incomingdocument WHERE id = ?",
		document.ID,
	).Scan(&status); err != nil {
		t.Fatal(err)
	}
	if status != "processed" {
		t.Fatalf("document status = %q, want processed", status)
	}
	var itemID sql.NullInt64
	var reportDate, rawName, rawCounts string
	var price float64
	var quantity int64
	if err := database.QueryRow(`
		SELECT item_id, CAST(report_date AS TEXT), raw_name, raw_counts, price, quantity
		FROM transactions_incomingtransaction WHERE document_id = ?
	`, document.ID).Scan(&itemID, &reportDate, &rawName, &rawCounts, &price, &quantity); err != nil {
		t.Fatal(err)
	}
	if !itemID.Valid || itemID.Int64 != 5 || reportDate != "2026-12-07" ||
		rawName != "Item" || price != 12.5 || quantity != 2 || rawCounts != `[2]` {
		t.Fatalf(
			"saved OCR transaction = item:%v date:%q name:%q counts:%q price:%v quantity:%d",
			itemID,
			reportDate,
			rawName,
			rawCounts,
			price,
			quantity,
		)
	}
}

func TestProcessGeminiFailureRequeuesDocumentAndSavesIntegrationError(t *testing.T) {
	model := &mockModelClient{err: errors.New("Gemini unavailable")}
	worker, database, document := newOCRTestWorker(t, ".png", validPNG(t), model)
	err := worker.process(context.Background(), document)
	assertFailureKind(t, err, geminiFailure)

	var failure *processingError
	if !errors.As(err, &failure) || !worker.recordFailure(context.Background(), document, failure) {
		t.Fatal("could not record Gemini failure")
	}
	var status, lastError string
	if err := database.QueryRow(`
		SELECT d.status, s.last_error
		FROM integrations_incomingdocument d
		CROSS JOIN integrations_ocrintegrationstate s
		WHERE d.id = ? AND s.provider = 'gemini'
	`, document.ID).Scan(&status, &lastError); err != nil {
		t.Fatal(err)
	}
	if status != "downloaded" || !strings.Contains(lastError, "Gemini unavailable") {
		t.Fatalf("document/OCR state = %q/%q, want downloaded and Gemini error", status, lastError)
	}
}

func TestProcessInvalidGeminiResponsesMarkDocumentAsError(t *testing.T) {
	tests := []struct {
		name     string
		response *genai.GenerateContentResponse
	}{
		{name: "invalid JSON", response: modelResponse(`{"rows":`)},
		{name: "empty response", response: modelResponse("")},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			model := &mockModelClient{response: test.response}
			worker, database, document := newOCRTestWorker(t, ".png", validPNG(t), model)
			err := worker.process(context.Background(), document)
			assertFailureKind(t, err, fileFailure)

			var failure *processingError
			if !errors.As(err, &failure) || !worker.recordFailure(context.Background(), document, failure) {
				t.Fatal("could not record invalid Gemini response")
			}
			var status string
			if err := database.QueryRow(
				"SELECT status FROM integrations_incomingdocument WHERE id = ?",
				document.ID,
			).Scan(&status); err != nil {
				t.Fatal(err)
			}
			if status != "error" {
				t.Fatalf("document status = %q, want error", status)
			}
		})
	}
}

func TestProcessRejectsCorruptImageWithoutCallingGemini(t *testing.T) {
	model := &mockModelClient{}
	worker, database, document := newOCRTestWorker(
		t,
		".png",
		[]byte("not a PNG image"),
		model,
	)
	err := worker.process(context.Background(), document)
	assertFailureKind(t, err, fileFailure)
	if model.calls != 0 {
		t.Fatalf("Gemini calls = %d, want 0 for corrupt image", model.calls)
	}

	var failure *processingError
	if !errors.As(err, &failure) || !worker.recordFailure(context.Background(), document, failure) {
		t.Fatal("could not record corrupt-image failure")
	}
	var status string
	if err := database.QueryRow(
		"SELECT status FROM integrations_incomingdocument WHERE id = ?",
		document.ID,
	).Scan(&status); err != nil {
		t.Fatal(err)
	}
	if status != "error" {
		t.Fatalf("document status = %q, want error", status)
	}
}

func TestProcessRejectsOversizedDocumentWithoutCallingGemini(t *testing.T) {
	model := &mockModelClient{}
	worker, _, document := newOCRTestWorker(
		t,
		".pdf",
		make([]byte, maxDocumentBytes+1),
		model,
	)
	err := worker.process(context.Background(), document)
	assertFailureKind(t, err, fileFailure)
	if model.calls != 0 {
		t.Fatalf("Gemini calls = %d, want 0 for oversized document", model.calls)
	}
}

func newOCRTestWorker(
	t *testing.T,
	extension string,
	fileContents []byte,
	model modelClient,
) (*OCRWorker, *sql.DB, storage.OCRDocument) {
	t.Helper()
	ctx := context.Background()
	root := t.TempDir()
	dbPath := filepath.Join(root, "ocr.sqlite3")
	const localName = "report"
	localFile := filepath.ToSlash(filepath.Join(
		"dropbox", "product_report", localName+extension,
	))
	database, err := sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	testhelper.SetupTestSchema(t, database)
	_, err = database.Exec(`
		INSERT INTO directory_itemtype (id, name, handle, is_product_group)
		VALUES (1, 'Goods', 'goods', TRUE);
		INSERT INTO directory_item (
			id, item_type_id, name, handle, price, is_active, order_number
		) VALUES (5, 1, 'Item', 'item', 12.5, TRUE, 1);
		INSERT INTO integrations_ocrintegrationstate (provider, is_active)
		VALUES ('gemini', TRUE);
	`)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := database.Exec(`
		INSERT INTO integrations_incomingdocument (
			id, document_type, dropbox_file_id, content_hash, original_name,
			dropbox_path, local_file, file_size, status, ocr_claim_owner,
			ocr_claim_until, created_at
		) VALUES (7, 'product_report', 'id:ocr-test', 'hash', 'report.pdf',
			'/report.pdf', ?, ?, 'processing', 'test-owner',
			'2099-12-30 00:00:00', '2026-12-07')
	`, localFile, len(fileContents)); err != nil {
		t.Fatal(err)
	}
	if err := database.Close(); err != nil {
		t.Fatal(err)
	}

	localPath := filepath.Join(root, "product_report", localName+extension)
	if err := os.MkdirAll(filepath.Dir(localPath), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(localPath, fileContents, 0o600); err != nil {
		t.Fatal(err)
	}
	repository, err := storage.Open(ctx, "", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if err := repository.Close(); err != nil {
			t.Errorf("close OCR test repository: %v", err)
		}
	})
	queryDB, err := sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if err := queryDB.Close(); err != nil {
			t.Errorf("close OCR test query database: %v", err)
		}
	})

	return &OCRWorker{
			repository:  repository,
			model:       model,
			downloadDir: root,
			registry:    parsers.NewRegistry(),
			logger:      slog.New(slog.NewTextHandler(io.Discard, nil)),
		},
		queryDB,
		storage.OCRDocument{
			ID:           7,
			DocumentType: "product_report",
			LocalFile:    filepath.ToSlash(filepath.Join("dropbox", "product_report", localName+extension)),
			Owner:        "test-owner",
		}
}

func modelResponse(text string) *genai.GenerateContentResponse {
	return &genai.GenerateContentResponse{
		Candidates: []*genai.Candidate{
			{Content: &genai.Content{Parts: []*genai.Part{genai.NewPartFromText(text)}}},
		},
	}
}

func validPNG(t *testing.T) []byte {
	t.Helper()
	var contents bytes.Buffer
	img := image.NewRGBA(image.Rect(0, 0, 1, 1))
	img.Set(0, 0, color.White)
	if err := png.Encode(&contents, img); err != nil {
		t.Fatal(err)
	}
	return contents.Bytes()
}

func assertFailureKind(t *testing.T, err error, want failureKind) {
	t.Helper()
	var failure *processingError
	if !errors.As(err, &failure) {
		t.Fatalf("processing error type = %T, want processingError", err)
	}
	if failure.kind != want {
		t.Fatalf("failure kind = %d, want %d", failure.kind, want)
	}
}

func TestMissingLocalDocumentIsRequeuedWithShortBackoff(t *testing.T) {
	ctx := context.Background()
	root := t.TempDir()
	dbPath := filepath.Join(root, "ocr.sqlite3")
	database, err := sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	testhelper.SetupTestSchema(t, database)
	_, err = database.Exec(`
		INSERT INTO integrations_incomingdocument (
			id, document_type, dropbox_file_id, original_name, dropbox_path, local_file, status,
			ocr_claim_owner, ocr_claim_until, created_at
		) VALUES (
			7, 'product_report', 'id:missing', 'not-downloaded.pdf', '/not-downloaded.pdf',
			'dropbox/product_report/not-downloaded.pdf', 'processing', 'test-owner',
			'2099-12-30 00:00:00', '2026-12-07'
		);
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

	triggerCalls := 0
	worker := &OCRWorker{
		repository:  repository,
		downloadDir: root,
		registry:    parsers.NewRegistry(),
		logger:      slog.New(slog.NewTextHandler(io.Discard, nil)),
		onMissingFile: func() {
			triggerCalls++
		},
	}
	document := storage.OCRDocument{
		ID:           7,
		DocumentType: "product_report",
		LocalFile:    "dropbox/product_report/not-downloaded.pdf",
		Owner:        "test-owner",
	}
	err = worker.process(ctx, document)
	if err == nil {
		t.Fatal("processing missing document succeeded")
	}
	var failure *processingError
	if !errors.As(err, &failure) {
		t.Fatalf("processing error type = %T, want processingError", err)
	}
	if failure.kind != retryableFailure {
		t.Fatalf("failure kind = %d, want retryableFailure", failure.kind)
	}
	if !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("processing error %v does not wrap os.ErrNotExist", err)
	}
	if triggerCalls != 1 {
		t.Fatalf("sync trigger calls = %d, want 1", triggerCalls)
	}
	if got := retryDelay(failure); got != 5*time.Second {
		t.Fatalf("missing-file retry delay = %s, want 5s", got)
	}
	if got := retryDelay(&processingError{kind: retryableFailure, err: errors.New("temporary error")}); got != geminiBackoff {
		t.Fatalf("other retry delay = %s, want %s", got, geminiBackoff)
	}

	if !worker.recordFailure(ctx, document, failure) {
		t.Fatal("recordFailure stopped the worker")
	}
	database, err = sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	defer database.Close()
	var status string
	if err := database.QueryRow(
		"SELECT status FROM integrations_incomingdocument WHERE id = 7",
	).Scan(&status); err != nil {
		t.Fatal(err)
	}
	if status != "downloaded" {
		t.Fatalf("missing document status = %q, want downloaded", status)
	}
}

func TestTriggerSyncPeriodicallyStopsWithContext(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	calls := make(chan struct{}, 1)
	done := make(chan struct{})
	go func() {
		defer close(done)
		triggerSyncPeriodically(ctx, func() {
			select {
			case calls <- struct{}{}:
			default:
			}
		}, 10*time.Millisecond)
	}()

	select {
	case <-calls:
	case <-time.After(time.Second):
		cancel()
		t.Fatal("periodic sync trigger was not called")
	}
	cancel()
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("periodic sync trigger did not stop after context cancellation")
	}
}

func TestResolveLocalFileUsesDownloadDirectoryAndRejectsTraversal(t *testing.T) {
	root := t.TempDir()
	path, err := resolveLocalFile(root, "dropbox/product_report/report.pdf")
	if err != nil {
		t.Fatal(err)
	}
	if want := filepath.Join(root, "product_report", "report.pdf"); path != want {
		t.Fatalf("resolved path = %q, want %q", path, want)
	}

	for _, localFile := range []string{
		"dropbox/../secrets.txt",
		"other/report.pdf",
		filepath.Join(root, "report.pdf"),
	} {
		if _, err := resolveLocalFile(root, localFile); err == nil {
			t.Errorf("resolveLocalFile(%q) succeeded, want error", localFile)
		}
	}
}
