# Security

How the wizard protects users, their data and the environment it runs in, and what is left to the organisation that runs it.

## Sign-in and access

- Every user signs in. The web app calls the API with a shared service secret, and the API refuses calls without it when the secret is set.
- A session belongs to its user. Another user's session looks the same as one that does not exist.
- The sign-in service names the admins. Admins manage users, settings and usage. The usage page shows amounts and session names, not conversations. A session's name is taken from the start of the user's first message, unless the user renames it.
- If a gate needs a second approver, a user with the approver mark may read that session while it waits for approval.

## Files that users upload

- The file's type is checked from its content, not only from its name.
- Office documents with macros or ActiveX controls and PDF files with scripts, launch actions or rich media are refused.
- With the malware scanner on, every file is scanned. If the scanner does not answer, the file is refused.
- With the content check on, images and documents with hate, sexual content, violence or self-harm are refused before they are stored. The files are sent to the checking service that the installation names. Recordings and videos are not checked. An admin can turn the check off in the settings, and the change is in the audit records.
- When an uploaded file seems to contain personal identity codes, bank account or payment card numbers, phone numbers or email addresses, the user is told and decides whether to remove it. The wizard's own server reads the file. Names, addresses and what images show are not detected.
- A user can ask for a review of a refused file. The file is then kept apart from the sessions for at most 14 days. An admin sees it under Refused files, and either allows it for that user or keeps it refused. The automatic check can be wrong in both directions.

## The agent and generated code

- The agent has a limited set of tools, and each call is checked before it runs.
- Content in files is data. It does not give the agent new permissions, but a person should still check the result before approving it.
- Web search is off unless the installation allows it (`WIZARD_WEB_SEARCH=1`). Then the Advanced tier's agent can search the web, and an admin can turn search off. The search query goes to the model provider's search service, and the agent's instructions forbid personal data or the session's file contents in it. Searches count as metered calls, like schema generation does. The agent never opens pages itself.
- Generated code runs in the sandbox without administrator rights, with a time limit. The installation's network rules limit what a run can reach.
- The agent can change the code after a test run. The next test run on the PoC tab then waits until the user has been shown the changes and starts it. This does not apply to the other places where the package's code is run, such as the automatic check of the package and the test cases.

## Stored data

| Data | Protection |
|---|---|
| Conversations and blueprints | Encrypted in the database when the installation has an encryption key |
| Model providers' keys saved in the settings | Always encrypted, never shown again after saving |
| Session files | Protected by the installation's storage |
| User's identity in sessions | An identifier instead of the e-mail address |

- A user can export and delete their own sessions. A protected session is not deleted.
- The default retention period is 90 days from a session's last change. The removal is a job of its own that the installation turns on; without it nothing is removed automatically.
- Deleting a session does not reach backups, or monitoring data already stored.

## Usage limits

Cost caps apply to a session, a user and the whole installation. There are also limits on simultaneous agents, test runs and files. An admin can lower the installation's limits but not raise them. An admin can give one user a higher cap than their tier has, up to the highest user cap of the installation.

When a user works with their own API key, the session's and the user's caps do not apply to the agent's replies. The installation's cap still does.

## The organisation's own tasks

- Decide who gets an account, who is an admin and who approves gates.
- Name who reviews refused files, and agree on what they do if a file may be illegal: do not copy or forward it.
- Keep the encryption keys safe outside the installation as well: without them the stored data cannot be read.
- Turn on the removal of old sessions, and check that it runs.
- Take backups and test that they can be restored.
- Tell users what data may be entered, and agree on data processing with the model provider.
- Keep the installation up to date.
- Review the generated solution before production use. A PoC is not a production system.
