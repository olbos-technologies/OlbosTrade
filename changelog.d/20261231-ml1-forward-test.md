## Unreleased — a forward test of one signal rule, fixed in advance

- `signal_forward_test.py` asks one question about signals made from 11 January 2027 on: do new signals beat SPY after costs, when repeats of the session before are left out? The rule, the 120 sessions and the pass mark are fixed in the script, and a test fails if they change.
- It prints counts only until the end, around 3 August 2027, and then one verdict. It gives no verdict if signal scoring changed, too many prices are missing, or a period has too few days.
- Research only and offline, on the file from `signal_replay_snapshot.py`. Trading, scoring and the database are not touched. During the test, changing signal scoring, the minimum confidence, paper or live mode, or the list of stocks means starting it again.
