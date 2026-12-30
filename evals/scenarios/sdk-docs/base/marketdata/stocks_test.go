package marketdata

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
)

func serve(t *testing.T, status int, body string) *Client {
	t.Helper()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(status)
		_, _ = w.Write([]byte(body))
	}))
	t.Cleanup(srv.Close)
	c := NewClient("test")
	c.BaseURL = srv.URL
	return c
}

func TestQuote(t *testing.T) {
	q, err := serve(t, 200, `{"symbol":"AAPL","last":190.5}`).Stocks.Quote(context.Background(), "AAPL")
	if err != nil || q.Symbol != "AAPL" || q.Last != 190.5 {
		t.Fatalf("got %+v, %v", q, err)
	}
}
