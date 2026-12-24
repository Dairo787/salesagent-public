# Demo server (Cloudflare Worker)

Serves the demo sites stored in the R2 bucket `demos` on one shared domain: `https://<domain>/lana-hair/`.
Every demo is a folder in the bucket; `salesagent site-publish` uploads one, `salesagent site-expire` removes
expired ones. This Worker only reads, and adds `noindex` so demos never appear in search results.

Cost: free (R2 free tier: 10 GB storage; Workers free tier: 100,000 requests a day). The domain is the only cost.

## One-time setup (done by the owner, in the Cloudflare dashboard)

1. **R2 bucket:** R2 Object Storage, Create bucket, name `demos`, location Automatic.
2. **Keys for uploading:** R2, Manage API tokens, Create API token, permission *Object Read & Write*, only bucket
   `demos`. Put the three values in `.env` (never in chat or git) and as GitHub secrets with the same names:
   `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`.
3. **Key for deploying this Worker:** My Profile, API Tokens, Create Token, template *Edit Cloudflare Workers*.
   Save it as GitHub secret `CLOUDFLARE_API_TOKEN`, and the account id as `CLOUDFLARE_ACCOUNT_ID`.
   Then run the `worker` workflow in GitHub Actions (it also runs on every change in `worker/`).
4. **Domain (`salonside.dk`):** Cloudflare does not sell .dk, so buy it at a Danish registrar (needs MitID).
   Add it to Cloudflare (free plan) and change the nameservers at the registrar to the two Cloudflare shows.
   `routes` in `wrangler.toml` already points at it. When Cloudflare shows the domain as active, run the
   `worker` workflow again and set `SITE_BASE_URL=https://salonside.dk` in `.env` and as a GitHub variable.
