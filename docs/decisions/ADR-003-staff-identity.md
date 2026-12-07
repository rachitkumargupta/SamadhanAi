# ADR-003: External staff identity with Samadhan-owned authorization

**Status:** Implemented in the application; provider project setup and live sign-in remain evaluator tasks.  
**Decision date:** 2026-12-07

## Context

Samadhan needs staff sign-in without storing staff passwords, while roles, capabilities, municipal references, and complaint scopes must remain controlled by Samadhan. The React client uses Vite and the API uses FastAPI. A small evaluator deployment needs email/password sign-in and public-key JWT verification without an additional paid service.

## Options reviewed

| Provider | Free allowance verified from official pricing | Authentication and verification | Fit / limitation |
|---|---|---|---|
| Supabase Auth | $0 plan; 50,000 monthly active users; two active projects. A free project may pause after a week of low activity. | Email/password; React SDK; asymmetric JWT signing keys with a JWKS discovery endpoint. | Best fit for existing React client and FastAPI JWKS verification. Free project inactivity may interrupt a demonstration. |
| Auth0 | Free plan lists up to 25,000 external active users. | Password connection and standards-based JWT/JWKS integration. | Sufficient user allowance, but free tenant/team member limit is three; no advantage over the existing Supabase integration fit. |
| Clerk | Free Hobby plan lists 50,000 monthly retained users per app. | React SDK and JWT/JWKS verification are available. | Suitable, but its user metric differs from MAU and the project already has the simpler Supabase URL/client pattern. |

Official sources: [Supabase pricing](https://supabase.com/pricing), [free-project pausing](https://supabase.com/docs/guides/platform/free-project-pausing), [password authentication](https://supabase.com/docs/guides/auth/passwords), [React quickstart](https://supabase.com/docs/guides/auth/quickstarts/react), [JWT signing keys/JWKS](https://supabase.com/docs/guides/auth/signing-keys), [Auth0 pricing](https://auth0.com/pricing), [Auth0 team limits](https://support.auth0.com/center/s/article/auth0-tenant-and-team-member-limits-by-subscription-tier), [Clerk pricing](https://clerk.com/pricing), and [Clerk token verification](https://clerk.com/docs/reference/backend/verify-token). Recheck vendor pricing and plan terms before deployment; these can change.

## Decision

Use Supabase Auth for external staff authentication. The React app uses `@supabase/supabase-js` email/password sign-in. The API validates the token signature from `https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json`, plus the exact issuer, `authenticated` audience, expiration, configured `kid`, and configured algorithm (`ES256` by default; `RS256` is also supported). Signing keys are cached by PyJWT's JWKS client and can be refreshed by key ID when the provider rotates keys. Supabase legacy HS256 project signing is not accepted by this integration. Configure an asymmetric signing key in the Supabase dashboard and match `SUPABASE_JWT_ALGORITHM` to its `alg`.

The API maps verified `(issuer, sub)` to an active `StaffPrincipal`. JWT role/permission claims are ignored. Active Samadhan capability grants and jurisdiction/ward/department scopes are loaded from PostgreSQL for every request, so deactivation or grant revocation applies on the next request. The browser client keeps the session in memory (`persistSession: false`); refresh requires staff to sign in again. No provider password or access token is stored in Samadhan's database.

## Authorization model

| Samadhan role | Default allowed capabilities |
|---|---|
| Officer | `complaint:resolve`, `monitoring_notifications:read` |
| Department Administrator | `complaint_analysis:review`, `complaint:routing:assign`, `complaint:monitoring:register`, `monitoring_notifications:read` |
| Independent Reviewer | `complaint_verification:review`, `monitoring_notifications:read` |
| Senior Authority | `complaint_verification:senior_review`, `monitoring:escalation:read`, `monitoring_notifications:read` |
| System Administrator | `staff:manage` |
| Policy Administrator | `policy:manage` (reserved; no policy-management endpoint is implemented in this staff workflow) |

Protected workflows require capabilities, role checks where specified, and resource scope. Routing assignment additionally requires a recorded approval for the proposal issue, active approved department/officer/SLA references, an active mapped officer with `complaint:resolve`, and matching scope. Assignment and creation of the Agent 3 monitoring case are one transaction. Review decisions and staff-access changes are persisted with reasons and authorization audit records. Notifications are recipient scoped.

## Provisioning and evaluator setup

1. Create a free Supabase project. Enable email/password sign-in and configure an asymmetric ES256 signing key under Auth signing keys; leave legacy signing disabled for the API path. Add the local frontend callback/redirect URL if using provider email confirmation.
2. Set server `.env`: `SUPABASE_URL`, `SUPABASE_JWT_AUDIENCE=authenticated`, `SUPABASE_JWT_ALGORITHM=ES256`. Set frontend `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` using the project URL and publishable/anon key. Only the public anon/publishable key belongs in Vite variables; never put the service-role key there.
3. Run the additive Alembic migration. Create one evaluator Supabase user in Auth users. Sign in once to establish that the account exists, then obtain its immutable Auth user UUID (`sub`) from the dashboard.
4. Before any staff principals exist, run `python -m backend.scripts.bootstrap_staff_admin` once. Enter the first system administrator's actual Supabase UUID and display name. The script refuses to run after a staff principal already exists. Policy administrators do not receive staff-provisioning access.
5. Sign in to the staff portal as that administrator. Use the protected staff provisioning API to map each provider UUID to its municipal reference subject, role, explicit capabilities, and verified jurisdiction/ward/department scopes. Synthetic `demo:*` reference subjects are not credentials; map real Auth users to those subjects only for the clearly labelled evaluator dataset.
6. Provision officers with active `complaint:resolve` grants before an assignment can be made. Provision Independent Reviewer and Senior Authority identities separately and map each to an active matching `MonitoringAuthority` reference. Keep the assigned officer and reviewer identities separate.
7. Confirm `/api/v1/staff/me` reports the intended profile and then exercise each workflow through the UI. A provider project paused after inactivity must be restored before the demo.

## Consequences and limits

- New migrations add staff principals, grants, scopes, authorization audit, and human recommendation review records. Existing complaints, media, monitoring cases, notifications, and synthetic references are retained.
- Automated tests use generated keys and mocked JWKS responses. This does not prove a configured Supabase project or real provider user works.
- A Supabase free project can pause after a week of low activity. The default Supabase email service is best-effort/rate-limited; evaluators may need to create users directly in the dashboard rather than rely on signup email.
- Local development still requires outbound HTTPS to fetch JWKS on cache misses. If the identity provider is unavailable and no matching key is cached, staff requests fail closed with a temporary service error.
- Municipal staff identity, authority mapping, role assignment, SLA references, and deployment policy must be supplied by the evaluator/municipality. No official rule or staff account is created by this ADR.
