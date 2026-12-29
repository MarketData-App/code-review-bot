# How this SDK differs from the others

| Concern | Go |
|---|---|
| Errors | returned as the last value, never thrown |
| Cancellation | a `context.Context` is the first parameter of every method |
| Money | `float64`; Go has no native decimal type |
