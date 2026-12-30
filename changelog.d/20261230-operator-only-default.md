## Unreleased — signed-in users reach only what is meant for them

- Every address in the API now answers only the operator unless it is on a reviewed list in `backend/app/api/access.py`. The list holds public market information, the daily signal calendar, and the caller's own sign-in, journal, trade history and broker connections. A new address is closed until someone adds it.
- The operator is the owner of `OPERATOR_ORGANIZATION_ID`, or the only user when it is not set. With several users and no valid setting, nobody is the operator and those addresses stay closed.
- The operator key no longer stands in for being the operator. It still works by itself for the emergency stop, but starting again after a stop needs the operator.
- A journal entry can only be linked to the caller's own trade, and shows the details of no other.
- Nothing changes for the operator, or while sign-in is switched off. No database change.
