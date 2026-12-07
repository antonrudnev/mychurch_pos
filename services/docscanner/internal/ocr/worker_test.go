package ocr

import (
	"context"
	"database/sql"
	"errors"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"testing"
	"time"

	"docscanner/internal/parsers"
	"docscanner/internal/storage"
)

func TestMissingLocalDocumentIsRequeuedWithShortBackoff(t *testing.T) {
	ctx := context.Background()
	root := t.TempDir()
	dbPath := filepath.Join(root, "ocr.sqlite3")
	database, err := sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	_, err = database.Exec(`
		CREATE TABLE directory_itemtype (
			id INTEGER PRIMARY KEY,
			handle TEXT NOT NULL,
			is_product_group BOOLEAN NOT NULL
		);
		CREATE TABLE directory_item (
			id INTEGER PRIMARY KEY,
			item_type_id INTEGER NOT NULL,
			name TEXT NOT NULL,
			handle TEXT NOT NULL,
			price NUMERIC,
			is_active BOOLEAN NOT NULL,
			order_number INTEGER NOT NULL
		);
		CREATE TABLE integrations_incomingdocument (
			id INTEGER PRIMARY KEY,
			status TEXT NOT NULL,
			error_message TEXT NOT NULL DEFAULT ''
		);
		INSERT INTO integrations_incomingdocument (id, status)
		VALUES (7, 'processing');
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
