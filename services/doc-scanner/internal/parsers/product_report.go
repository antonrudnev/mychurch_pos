package parsers

import (
	_ "embed"
	"encoding/json"
	"fmt"
	"math"
	"strings"

	"doc-scanner/internal/storage"

	"google.golang.org/genai"
)

type ProductReportParser struct{}

//go:embed prompts/product_report.txt
var productReportPrompt string

type productReportResponse struct {
	ReportDate string              `json:"report_date"`
	Rows       []productReportItem `json:"rows"`
}

type productReportItem struct {
	RawName string  `json:"raw_name"`
	Counts  []int   `json:"counts"`
	Price   float64 `json:"price"`
}

func (ProductReportParser) SystemInstruction(catalog []storage.CatalogItem) string {
	var items strings.Builder
	for _, item := range catalog {
		if item.ItemType == "candle" {
			continue
		}
		fmt.Fprintf(&items, "- Артикул: %q; цена за единицу: %.2f\n", item.Name, item.Price)
	}
	return strings.TrimSpace(productReportPrompt) +
		"\n\nАктивные товары (name — артикул, price — цена):\n" + items.String()
}

func (ProductReportParser) ResponseSchema() *genai.Schema {
	return &genai.Schema{
		Type: genai.TypeObject,
		Properties: map[string]*genai.Schema{
			"report_date": {Type: genai.TypeString, Description: "Дата YYYY-MM-DD или пустая строка"},
			"rows": {
				Type: genai.TypeArray,
				Items: &genai.Schema{
					Type: genai.TypeObject,
					Properties: map[string]*genai.Schema{
						"raw_name": {Type: genai.TypeString},
						"counts":   {Type: genai.TypeArray, Items: &genai.Schema{Type: genai.TypeInteger}},
						"price":    {Type: genai.TypeNumber},
					},
					Required: []string{"raw_name", "counts", "price"},
				},
			},
		},
		Required:         []string{"report_date", "rows"},
		PropertyOrdering: []string{"report_date", "rows"},
	}
}

func (ProductReportParser) Parse(
	data []byte,
	catalog []storage.CatalogItem,
) ([]storage.IncomingTransaction, error) {
	var response productReportResponse
	if err := decodeResponse(data, &response); err != nil {
		return nil, err
	}
	itemsByName := make(map[string][]storage.CatalogItem)
	for _, item := range catalog {
		if item.ItemType == "candle" {
			continue
		}
		name := normalizedName(item.Name)
		if name != "" {
			itemsByName[name] = append(itemsByName[name], item)
		}
	}

	transactions := make([]storage.IncomingTransaction, 0, len(response.Rows))
	for _, row := range response.Rows {
		quantity := sumCounts(row.Counts)
		if quantity <= 0 {
			continue
		}

		var itemID *int64
		price := row.Price
		matches := itemsByName[normalizedName(row.RawName)]
		var matchedItem *storage.CatalogItem
		if len(matches) == 1 {
			matchedItem = &matches[0]
		} else if len(matches) > 1 && row.Price > 0 {
			for index := range matches {
				if math.Abs(matches[index].Price-row.Price) < 0.005 {
					matchedItem = &matches[index]
					break
				}
			}
		}
		if matchedItem != nil {
			itemID = &matchedItem.ID
			if price <= 0 {
				price = matchedItem.Price
			}
		}
		if price < 0 || math.IsNaN(price) || math.IsInf(price, 0) {
			price = 0
		}
		rawCounts, err := json.Marshal(row.Counts)
		if err != nil {
			return nil, fmt.Errorf("encode product raw counts: %w", err)
		}
		transactions = append(transactions, storage.IncomingTransaction{
			ReportDate: normalizedDate(response.ReportDate),
			ItemID:     itemID,
			Price:      price,
			Quantity:   quantity,
			RawName:    boundedRawName(row.RawName),
			RawCounts:  rawCounts,
		})
	}
	return transactions, nil
}
