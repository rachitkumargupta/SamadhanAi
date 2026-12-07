# Demo Staff Setup

This guide provisions real Supabase Auth users into Samadhan AI's existing synthetic evaluator directory. All municipality names, departments, wards, officers, SLAs, senior authorities, and reviewers described here are **fictional demo references**, not official municipal records or policy.

## Before you start

- The seeded demo references must already exist. This project currently has them; **do not rerun the seed script for this setup**.
- Use the existing system administrator Auth account already bootstrapped in Samadhan. Do not change its role or grants.
- Create or confirm separate real Supabase Auth accounts for each additional persona below. Do not reuse the administrator account, fabricate UUIDs, or create app records for users that do not exist in Supabase Auth.
- Copy each account's actual Supabase Auth UUID from the Supabase Dashboard. The UUID is the `identity_subject` used by Samadhan.
- Open the app at `http://127.0.0.1:5173`, sign in at **Staff**, and open the **Staff access** tab. The logged-in system administrator must have the existing `staff:manage` capability.

The administrator dashboard posts to `POST /api/v1/staff/admin/principals`. It validates roles, grants, active reference mappings, and scopes, and writes an authorization audit record. Capabilities cannot exceed the selected role's allowed set. For directory-backed roles, the directory subject must match an active synthetic reference. Each principal's scopes must refer to an active jurisdiction/ward/department.

## Personas to provision

For a complete evaluator flow, provision four **separate** Auth users in addition to the existing administrator:

| Persona | Samadhan role | `directory_subject` | Required capabilities | Minimum scope |
|---|---|---|---|---|
| Routing and analysis reviewer | `department_administrator` | Omit the field; Samadhan uses the actual Auth UUID | `complaint_analysis:review`, `complaint:routing:assign`, `complaint:monitoring:register`, `monitoring_notifications:read` | Jurisdiction `SAMADHAN-DEMO-MUNICIPALITY` |
| Roads officer | `officer` | `demo:officer:roads-01` | `complaint:resolve`, `monitoring_notifications:read` | Department `DEMO_ROADS` in `SAMADHAN-DEMO-MUNICIPALITY` |
| Roads senior authority | `senior_authority` | `demo:senior:roads-01` | `monitoring:escalation:read`, `monitoring_notifications:read` | Department `DEMO_ROADS` in `SAMADHAN-DEMO-MUNICIPALITY` |
| Independent reviewer | `independent_reviewer` | `demo:reviewer:01` | `complaint_verification:review`, `monitoring_notifications:read` | Jurisdiction `SAMADHAN-DEMO-MUNICIPALITY` |

The `demo:` subjects above already exist in the loaded synthetic reference dataset. Select a subject only once; a directory subject can be assigned to only one Samadhan principal. You can use the second roads officer or reviewer if the first subject is already mapped.

### Provisioning procedure

For each persona:

1. Create or confirm the actual user in **Supabase Dashboard → Authentication → Users**. Supabase account creation and credential distribution are user/team actions; this repository does not create Auth users.
2. In **Staff access**, choose **Provision a provider identity** and edit the JSON payload. Use the real UUID from the selected Supabase user for `identity_subject`; do not paste a password, access token, or API key.
3. Enter the persona's exact role, allowed capabilities, and scope from the table. The sample payload shape is:

```json
{
  "identity_subject": "<actual-supabase-auth-user-uuid>",
  "directory_subject": "<exact-existing-demo-subject-if-required>",
  "display_name": "<demo display name>",
  "role": "<role from the table>",
  "capabilities": ["<only capabilities listed for that role>"],
  "scopes": [
    {
      "scope_type": "jurisdiction",
      "jurisdiction_id": "SAMADHAN-DEMO-MUNICIPALITY"
    }
  ],
  "reason": "Provision synthetic evaluator persona"
}
```

For an officer or senior authority, set the scope to `"scope_type": "department"`, `"jurisdiction_id": "SAMADHAN-DEMO-MUNICIPALITY"`, and `"department_id": "DEMO_ROADS"`. For the reviewer use the jurisdiction scope shown. For the department administrator omit `directory_subject`; the API defaults it to that person's Auth UUID. Replace the example values in the JSON with the real account UUID and the exact row values from the table. JSON does not allow comments or trailing commas.

4. Select **Create staff principal**. If validation rejects the request, read the visible response and correct the role, exact directory subject, capability, or scope; do not bypass the check.
5. Confirm the new principal appears with the expected role, grants, and scope in the admin list.
6. If a scope needs correction later, use the **Resource scopes** controls on that principal's card to add or remove a scope with a reason. The API validates the reference and audit-logs the change.
7. Sign out of the administrator and sign in as the newly provisioned user. Confirm the dashboard exposes only the tabs allowed by that user's capabilities.

### Verify each identity

After signing in as a persona, the frontend calls `GET /api/v1/staff/me`. In the browser's Developer Tools **Network** panel, inspect the JSON response for the expected `role`, `capabilities`, and `scopes`. Do not copy, screenshot, or share the Authorization header or access token. The dashboard should show:

- **Department administrator:** Analysis review, Routing, and Notifications.
- **Officer:** My assigned work and Notifications.
- **Senior authority:** Escalations and Notifications.
- **Independent reviewer:** Verification and Notifications.

An empty queue is expected before the demo workflow creates work for that persona. A role/profile mismatch should be corrected through the authorized administrator workflow, not by editing the JWT or database manually.

## Administrator versus department administrator

The existing **system administrator** is for account provisioning (`staff:manage`). That role intentionally does not grant routing or complaint-review powers. Use a separate `department_administrator` account to approve routing proposals and assign work. Do not elevate or reuse the system administrator as an officer, senior authority, or reviewer.

## If provisioning fails

- **401:** Sign in again; the Supabase session may be missing or expired.
- **403:** The caller is not the active system administrator with `staff:manage`.
- **409:** The Auth UUID or directory subject is already mapped. Do not create a duplicate; inspect the current principal list and select another existing synthetic subject if needed.
- **422 unmapped identity:** Select the exact active subject already present in the demo directory; check spelling and role type.
- **422 scope error:** Use the existing jurisdiction and active ward/department IDs from the table; ensure the scope shape matches its type.
- **422 capability error:** Use only the exact capabilities allowed for that role.

This guide does not create users or change authorization. Every demo principal created through the UI is persisted and audit-logged.
