## Unreleased — one guided command to restart the Contabo Gateway

- `deploy/contabo/gateway_restart.sh` replaces the thirteen hand-pasted restart steps. It must be run from a terminal, asks for two typed confirmations, stops at the first check that fails and cannot turn trading on.
- Deploying or removing another application no longer blocks the next Gateway start. The firewall rules Docker changed are listed for review; any other firewall change is still refused.
- The Gateway is set to do its daily restart and Sunday sign-in inside its container instead of shutting down. This has not been observed on the server yet.
