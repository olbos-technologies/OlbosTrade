## Unreleased — Unproven signal models are no longer used for scoring

- A model file now scores signals only if it has acceptable validation metrics, a PASS from the model evaluator, a matching feature set and training data no older than 90 days; otherwise the rule-based heuristic scores and the health report says why. Model files saved before this change have no evaluation record and are rejected.
