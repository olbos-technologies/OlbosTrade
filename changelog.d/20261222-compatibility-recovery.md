## Unreleased — Disabled recovery command for an interrupted compatibility install

- The install tool now saves its plan beside the journal before the first change, and a new command rolls an interrupted install back to the exact baseline with the quarantine kept. Recovery is disabled (`LIVE_RECOVERY_ENABLED=False`); nothing is deployed or run on either server.
