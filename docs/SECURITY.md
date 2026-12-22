# Security, privacy and operation for a bank or a courier

What the service does today, how to switch it on, and what still needs a person: a lawyer, the client's security
team, or you. This is a technical guide, **not legal advice**.

## 1. Who may do what

| Role | Submit | Read | Review | Audit log | Erase |
|---|---|---|---|---|---|
| `uploader` (an ERP, a scanner) | yes | yes | | | |
| `reviewer` (accounts payable) | yes | yes | yes | | |
| `auditor` | | yes | | yes | |
| `admin` | yes | yes | yes | yes | yes |

Everyone with `read` sees every document in the installation. For two companies, run two installations.

**Systems: a named key.** `uv run docintel key --name erp --role uploader` prints the key (once) and the entry for
`DOCINTEL_API_KEYS`. The server stores only its SHA-256. To revoke it, remove the entry and restart.

**People: single sign-on.** The API accepts a token issued by the client's identity provider:

```bash
DOCINTEL_OIDC_ISSUER=https://login.microsoftonline.com/<tenant-id>/v2.0
DOCINTEL_OIDC_AUDIENCE=<application id>
DOCINTEL_OIDC_JWKS_URL=https://login.microsoftonline.com/<tenant-id>/discovery/v2.0/keys
DOCINTEL_OIDC_ROLE_CLAIM=roles
DOCINTEL_OIDC_ROLE_MAP={"AP-Reviewers": "reviewer", "Internal-Audit": "auditor"}
```

Signature, issuer, audience and expiry are checked. Someone without a mapped role gets 403. The program people use
(the bank's portal, or a review screen you build) performs the sign-in and sends the token. Tested with locally
signed tokens, not yet with a real Entra ID or Keycloak.

**Nothing configured:** only the same machine is served, and `docintel serve` refuses to listen on the network.

## 2. Audit log

Submissions, document views, decisions and erasures are recorded with the signed-in name. No document content is
stored in it. Each entry includes the hash of the previous one.

```bash
docintel audit                 # verifies the chain; exit code 1 if something was altered
docintel audit --csv > a.csv   # export for the auditor
```

Someone who controls the server could rewrite the whole chain. Send the `head` hash (printed by the command) to
another system every day: comparing it later reveals that too.

## 3. Retention and erasure

- `DOCINTEL_RETENTION_DAYS=90` erases finished documents and their data every day. Documents still waiting for a
  person are kept, and counted in the log line `retention`.
- `docintel purge --days 90 --dry-run` shows what would go.
- `DELETE /v1/jobs/{id}?reason=…` (admin) erases one document on request.
- Backups keep their own copies: give them the same lifetime.
- **Ask the client's accountant before choosing the number.** Fiscal documents have legal retention periods. If
  DocIntel holds the only copy of an invoice, 90 days is far too short.

## 4. Where the data goes

| Provider | Document text leaves the server? |
|---|---|
| `rules` | No |
| `ollama` | No, when Ollama runs on the same server or network |
| `anthropic` | **Yes**: the text goes to Anthropic. The client must agree in writing first. |

## 5. Installing it

`docker compose up -d` runs it without root, with a read-only filesystem, listening on the server itself.
`docker compose --profile https up -d` with `DOCINTEL_DOMAIN` adds HTTPS. Also:

- Encrypt the server's disk: uploads and the database are not encrypted by the application.
- Back up the `data` volume. Copying a live SQLite file can corrupt it: use `sqlite3 jobs.sqlite3 ".backup copy.db"`.
- Keep `.env` readable only by its owner (`chmod 600 .env`).
- One instance per installation. SQLite does not support several servers.

## 6. Before using it with real documents

1. Get at least 100 real documents, with permission, covering the suppliers that matter.
2. Write the correct answers in a `manifest.json` with the same shape as `data/synthetic/manifest.json`. Have a
   second person check them.
3. Run `docintel eval --data <folder> --gate`. **Unsafe auto-approvals must be 0.**
4. Set `DOCINTEL_AUTO_APPROVE_THRESHOLD` from that result, then run it for a few weeks with a person checking
   everything before anything is approved automatically.

The published 100% was measured on 29 synthetic documents. Do not promise it to a client.

## 7. Checklist for the client's lawyer and security team

- [ ] Law 172-13 (personal data): purpose, consent or legal basis, who is responsible for the data, how people
      exercise access, correction and erasure.
- [ ] Contract with the provider (you): confidentiality, breach notification, subcontractors, return and deletion.
- [ ] For a bank: the supervisor's rules on outsourcing, cloud and cybersecurity. Ask the bank's compliance team
      which apply; do not guess.
- [ ] Penetration test by someone who did not write the code.
- [ ] Vulnerability scan of the image and dependencies, repeated on a schedule.
- [ ] Restore drill: restore a backup on another machine and run `docintel audit`.
- [ ] Who receives the alerts, and who answers at night.
