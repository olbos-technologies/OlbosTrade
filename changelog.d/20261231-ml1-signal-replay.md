## Unreleased — replay the recorded signals to see what costs them

- `signal_replay_snapshot.py` saves the recorded equity signals and public daily prices in one private file. It reads the database in one read-only transaction and nothing about accounts, positions or orders.
- `signal_replay.py` studies that file with no database and no network. It first repeats the outcome tracker's own rule and names every difference from the record. It then enters every signal at the next open and compares a plain 20-session hold, the recorded stops and targets, and an entry one session later, always on the same signals. New signals are told apart from repeats of the day before.
- Research only, totals only. No stop, target or score is searched for, and trading, scoring and the database are not touched.
