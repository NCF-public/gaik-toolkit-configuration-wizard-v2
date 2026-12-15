# Security

How the wizard protects users, their data and the environment it runs in, and what is left to the organisation that runs it.

## Sign-in and access

- Every user signs in. The web app calls the API with a shared service secret, and the API refuses calls without it when the secret is set.
- A session belongs to its user. Another user's session looks the same as one that does not exist.
- The sign-in service names the admins. Admins manage users, settings and usage. The usage page shows amounts and session names, never messages.
- If a gate needs a second approver, a user with the approver mark may read that session while it waits for approval.

## Files that users upload

- The file's type is checked from its content, not only from its name.
- Documents with macros or active content are refused.
- With the malware scanner on, every file is scanned. If the scanner does not answer, the file is refused.

## The agent and generated code

- The agent has a limited set of tools, and each call is checked before it runs.
- Content in files is data. It does not give the agent new permissions, but a person should still check the result before approving it.
- Generated code runs in the sandbox without administrator rights, with a time limit. The installation's network rules limit what a run can reach.

## Stored data

| Data | Protection |
|---|---|
| Conversations and blueprints | Encrypted in the database when the installation has an encryption key |
| Model providers' keys saved in the settings | Always encrypted, never shown again after saving |
| Session files | Protected by the installation's storage |
| User's identity in sessions | An identifier instead of the e-mail address |

- A user can export and delete their own sessions. A protected session is not deleted.
- The default retention period is 90 days from a session's last change. The removal is run by the installation.
- Deleting a session does not reach backups, or monitoring data already stored.

## Usage limits

Cost caps apply to a session, a user and the whole installation. There are also limits on simultaneous agents, test runs and files. An admin can lower the installation's limits but not raise them.

## The organisation's own tasks

- Decide who gets an account, who is an admin and who approves gates.
- Keep the encryption keys safe outside the installation as well: without them the stored data cannot be read.
- Take backups and test that they can be restored.
- Tell users what data may be entered, and agree on data processing with the model provider.
- Keep the installation up to date.
- Review the generated solution before production use. A PoC is not a production system.
