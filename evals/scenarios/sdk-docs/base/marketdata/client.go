// Package marketdata is the Go client for the Market Data API.
package marketdata

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
)

// Client calls the Market Data API.
type Client struct {
	BaseURL string
	Token   string
	HTTP    *http.Client
	Stocks  *StocksService
}

// NewClient returns a client for the production API.
func NewClient(token string) *Client {
	c := &Client{BaseURL: "https://api.marketdata.app", Token: token, HTTP: http.DefaultClient}
	c.Stocks = &StocksService{client: c}
	return c
}

func (c *Client) get(ctx context.Context, path string, out any) error {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, c.BaseURL+path, nil)
	if err != nil {
		return err
	}
	req.Header.Set("Authorization", "Bearer "+c.Token)
	resp, err := c.HTTP.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK && resp.StatusCode != http.StatusNonAuthoritativeInfo {
		return fmt.Errorf("marketdata: unexpected status %d", resp.StatusCode)
	}
	return json.NewDecoder(resp.Body).Decode(out)
}
