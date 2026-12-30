package testhelper

import (
	"database/sql"
	"testing"
)

func SetupTestSchema(t *testing.T, db *sql.DB) {
	t.Helper()
	_, err := db.Exec(`
		CREATE TABLE integrations_documentsyncstate (
			id INTEGER PRIMARY KEY,
			folder_path TEXT NOT NULL UNIQUE,
			document_type TEXT NOT NULL,
			is_active BOOLEAN NOT NULL DEFAULT TRUE,
			cursor TEXT,
			last_synced_at TIMESTAMP,
			last_error TEXT NOT NULL DEFAULT ''
		);
		CREATE TABLE integrations_incomingdocument (
			id INTEGER PRIMARY KEY,
			document_type TEXT NOT NULL,
			dropbox_file_id TEXT NOT NULL UNIQUE,
			content_hash TEXT NOT NULL DEFAULT '',
			original_name TEXT NOT NULL,
			dropbox_path TEXT NOT NULL,
			local_file TEXT NOT NULL,
			file_size BIGINT NOT NULL DEFAULT 0,
			status TEXT NOT NULL DEFAULT 'downloaded',
			error_message TEXT NOT NULL DEFAULT '',
			ocr_claim_owner TEXT,
			ocr_claim_until TIMESTAMP,
			created_at TIMESTAMP NOT NULL
		);
		CREATE TABLE integrations_ocrintegrationstate (
			id INTEGER PRIMARY KEY,
			provider TEXT NOT NULL UNIQUE,
			is_active BOOLEAN NOT NULL DEFAULT TRUE,
			last_processed_at TIMESTAMP,
			last_error TEXT NOT NULL DEFAULT ''
		);
		CREATE TABLE directory_itemtype (
			id INTEGER PRIMARY KEY,
			name TEXT NOT NULL UNIQUE,
			handle TEXT NOT NULL UNIQUE,
			is_product_group BOOLEAN NOT NULL DEFAULT FALSE,
			is_open_list BOOLEAN NOT NULL DEFAULT FALSE,
			order_number INTEGER NOT NULL DEFAULT 1
		);
		CREATE TABLE directory_item (
			id INTEGER PRIMARY KEY,
			item_type_id INTEGER NOT NULL REFERENCES directory_itemtype(id),
			name TEXT NOT NULL,
			handle TEXT NOT NULL UNIQUE,
			price NUMERIC,
			is_active BOOLEAN NOT NULL DEFAULT TRUE,
			order_number INTEGER NOT NULL DEFAULT 1
		);
		CREATE TABLE transactions_incomingtransaction (
			id INTEGER PRIMARY KEY,
			document_id INTEGER NOT NULL REFERENCES integrations_incomingdocument(id),
			report_date DATE,
			row_number INTEGER NOT NULL DEFAULT 1,
			item_id INTEGER REFERENCES directory_item(id),
			price NUMERIC NOT NULL,
			quantity INTEGER NOT NULL DEFAULT 1,
			raw_name TEXT NOT NULL DEFAULT '',
			raw_counts TEXT NOT NULL DEFAULT '[]',
			transaction_id INTEGER UNIQUE,
			processed_by_id INTEGER,
			is_deleted BOOLEAN NOT NULL DEFAULT FALSE,
			created_at TIMESTAMP NOT NULL
		);
	`)
	if err != nil {
		t.Fatalf("create test schema: %v", err)
	}
}
