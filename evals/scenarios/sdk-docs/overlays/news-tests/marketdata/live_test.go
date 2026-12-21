//go:build integration

package marketdata

import (
	"context"
	"os"
	"testing"
)

func liveClient(t *testing.T) *Client {
	t.Helper()
	token := os.Getenv("MARKETDATA_TOKEN")
	if token == "" {
		t.Fatal("MARKETDATA_TOKEN is not set")
	}
	return NewClient(token)
}

func TestLiveQuote(t *testing.T) {
	q, err := liveClient(t).Stocks.Quote(context.Background(), "AAPL")
	if err != nil || q.Symbol != "AAPL" || q.Last <= 0 {
		t.Fatalf("got %+v, %v", q, err)
	}
}

func TestLiveNews(t *testing.T) {
	n, err := liveClient(t).Stocks.News(context.Background(), "AAPL")
	if err != nil || n.Symbol != "AAPL" || n.Headline == "" || n.Source == "" {
		t.Fatalf("got %+v, %v", n, err)
	}
}
