# Migrating to 1.x

## From 0.x

- `GetQuote(symbol)` is now `client.Stocks.Quote(ctx, symbol)`. The context
  comes first; pass `context.Background()` when the caller has none.
