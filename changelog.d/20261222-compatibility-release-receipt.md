## Unreleased — Activation draft and disabled release receipt for the compatibility firewall tool

- A dry run can write a draft activation file for the owner to read and install; a verified install writes a review-only receipt draft, and a new publish tool can turn it into the three files quarantine release reads. Publication is disabled (`PUBLICATION_ENABLED=False`); nothing is deployed or run on either server.
