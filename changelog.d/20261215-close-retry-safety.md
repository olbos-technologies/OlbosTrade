## Unreleased — Manual close is now retry-safe

- A manual equity close that times out now answers HTTP 504 "outcome unknown" instead of a bare 500, and a second close of the same ticker is refused with HTTP 409 while one is in flight, unconfirmed after a timeout, or already resting at the broker. Previously each retry cancelled the earlier close (and the position's stop) and sent another, which could leave a short flipped to long. If the broker's order list cannot be read fresh, the close is refused rather than guessed. Covers /close-position and /close-untracked-position.
- Needs a backend rebuild; no migration, no new environment variable. Risk gates, kill switch and the entry order path are unchanged.
