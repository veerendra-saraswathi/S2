# 0016. Agents on behalf of whoever asked: token exchange through the s1aip client

Status: accepted (December 2026). Follows [0015](0015-governed-agents.md).

## Context

ADR 0015 gave the triage agent one identity that always acts for one configured
person (`s2-agent` on behalf of `supervisor`), and left "agents acting for
whoever asked" as later work.

[S.1aip](https://github.com/veerendra-saraswathi/S.1aip) is an assistant that
people question directly. It reads S2 with the asker's own token. When it
drafts something for approval, the proposal must:

- carry the asker's permissions, no more and no less;
- show in Approvals as an agent's work, on behalf of that person;
- be barred from approval by that same person.

## Decision

**Standard token exchange (RFC 8693) in Keycloak, through a confidential
client `s1aip`.**

- S.1aip sends the asker's access token to Keycloak, as `s1aip`, and gets back
  a token for `s2-api`. Keycloak 26's standard token exchange keeps the same
  subject and the same realm roles.
- The `s1aip` client's mappers add `s2_actor_type=agent`. They also set
  `s2_on_behalf_of` to the asker's username, using a user-property mapper, not
  a hardcoded value. So S2 sees an agent, acting for exactly the person who
  asked.
- A token can be exchanged only if its audience includes `s1aip`. The
  user-facing clients (`s2-cli`, `s2-workshop`) carry an `audience-s1aip`
  mapper for this. A service token cannot be turned into an agent token.

Nothing changes in the engine or in the policies. ADR 0015's rules apply as
they are:

- agents may apply only `agent_access: propose` actions, which require
  approval;
- an agent must give a rationale;
- the approver may be neither the agent nor the person it acts for. Here the
  agent's subject is the asker's own, so the asker cannot approve their own
  assistant's draft.

`make dev-s1aip-client` adds the client and mappers to a running stack. A new
stack gets them from `s2-realm.json`.

## Consequences

- The audit log records the asker's subject with `actor_type=agent`. A
  person's own actions and their assistant's actions stay distinguishable.
- Anyone who holds the `s1aip` client secret can turn a user token with that
  audience into an agent token for the same user. The secret is a dev value
  here. In production it belongs in a secret store and is rotated like any
  client secret.
- `s2-agent` (ADR 0015) is unchanged: it is still the scheduled triage agent
  with its own service account.
