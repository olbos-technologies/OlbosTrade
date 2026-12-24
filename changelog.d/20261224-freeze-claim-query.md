## Unreleased — Cutover freeze check looks at recent order claims

- The cutover steps that confirm no order is in progress now read the correct columns and refuse any order claim from the last 7 days. Older claims that were never closed no longer block the freeze; they are left unchanged.
