## Unreleased — paper accounts with a letter are recognised by the reconciliation read

- The authoritative reconciliation read refused IBKR paper accounts of the form `DU` + letter + digits with HTTP 422, which blocked the cutover evidence. They are now accepted; live accounts still are not.
