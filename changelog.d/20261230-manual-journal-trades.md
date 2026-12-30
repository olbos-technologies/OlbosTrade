## Unreleased — add trades to the journal by hand

- The journal has an Add trade button: stock or option, long or short, size, prices, dates, fees and notes. The result after fees is worked out and shows in the totals, the monthly calendar and the tag and rule views. Such a trade can be changed or deleted; one the desk recorded cannot.
- These are kept in their own table, `manual_trades`, away from the desk's positions, limits, reconciliation and scorecard. Nothing is sent to a broker. Each person sees only their own.
- A customer's monthly review states their numbers and gives no coaching. Losses in the journal now show a minus sign as well as the colour, and a journal that could not be read no longer looks empty.
- Needs migration 0050, which adds one empty table.
