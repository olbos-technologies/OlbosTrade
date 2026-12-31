## Unreleased — a blank price no longer becomes a signal's result

- A signal whose last day arrived from the price source without prices was recorded as expired at "not a number". Such days are now skipped, so the signal is judged on the next real day. Results already stored are not changed.
- The signal report leaves those results out and says how many there were. One of them used to turn every average into "nan".
