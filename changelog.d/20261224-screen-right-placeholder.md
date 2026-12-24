## Unreleased — the cutover order screen accepts IBKR's share-order placeholder

- IBKR reports the option field `right` as `?` on share orders but leaves it empty on the position, which the order screen read as two different contracts. It no longer does; option contracts are still compared exactly.
