# ADR-002: `Stocks.News` returns the latest article

## Status

Accepted

## Decision

`Stocks.News` returns one article, the latest, as `*News`. Date ranges are left
for a later method so that this one keeps a signature that cannot grow.
