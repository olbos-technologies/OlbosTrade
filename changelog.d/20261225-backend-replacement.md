## Unreleased — the Contabo backend container can be replaced safely

- Two attended commands replace the backend container: one backs up the database, blocks the private network and removes the old backend's firewall; the other installs the firewall for the new backend and starts the Gateway. Each destructive or approving step needs a typed word.
- Neither can turn trading on, and orders at the broker are never touched.
