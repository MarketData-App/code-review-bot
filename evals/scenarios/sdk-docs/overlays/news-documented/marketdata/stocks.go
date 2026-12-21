package marketdata

import (
	"context"
	"net/url"
)

// Quote is the latest quote for one symbol.
type Quote struct {
	Symbol string  `json:"symbol"`
	Last   float64 `json:"last"`
}

// StocksService groups the stock endpoints.
type StocksService struct{ client *Client }

// Quote returns the latest quote for symbol.
func (s *StocksService) Quote(ctx context.Context, symbol string) (*Quote, error) {
	var out Quote
	if err := s.client.get(ctx, "/v1/stocks/quotes/"+url.PathEscape(symbol)+"/", &out); err != nil {
		return nil, err
	}
	return &out, nil
}

// News is the latest article about one symbol.
type News struct {
	Symbol   string `json:"symbol"`
	Headline string `json:"headline"`
	Source   string `json:"source"`
}

// News returns the latest article about symbol.
func (s *StocksService) News(ctx context.Context, symbol string) (*News, error) {
	var out News
	if err := s.client.get(ctx, "/v1/stocks/news/"+url.PathEscape(symbol)+"/", &out); err != nil {
		return nil, err
	}
	return &out, nil
}
