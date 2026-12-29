# ADR-001: One client, one service per resource

## Status

Accepted

## Decision

`Client` holds the transport and the token. Each API resource is a service on
it, such as `client.Stocks`, so a new endpoint is a method on an existing
service rather than a new type the caller has to construct.
