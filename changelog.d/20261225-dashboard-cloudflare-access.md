## Unreleased — the dashboard can use Cloudflare's sign-in page instead of the browser popup

- A new setting, `DASH_LOGIN`, chooses between the browser popup (`basic`) and Cloudflare Access (`cloudflare`). The site does not start without a valid choice.
- The dashboard now answers only requests that arrive through Cloudflare, not requests sent straight to the server's address.
