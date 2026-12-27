# Compliance and privacy framework: GAIK Solution Wizard V2

This framework is for the organisation that installs and runs Solution Wizard V2 for real
users. It says what the software does for the GDPR and the EU AI Act, and what the
organisation decides, records and answers for itself.

It covers the wizard (web app, API, agent, test runs) and the optional
[AIOps stack](../gaik-aiops/README.md) that monitors it. It is not legal advice. The
gaik library, the demo app and the first Solution Wizard are not covered.

The settings themselves are in the guides: [INSTALL.md](../implementation_layer/deploy/INSTALL.md),
[SECURITY-SETUP.md](../implementation_layer/deploy/SECURITY-SETUP.md) and
[ENCRYPTION.md](../implementation_layer/deploy/ENCRYPTION.md).

## 1. Who is responsible for what

| | Who | What |
|---|---|---|
| The software | This project, as open source under the licence in [LICENSE](../LICENSE) | The code, the guides and the tests. No service, support or on-call duty comes with it |
| The installation | The installing organisation | Everything about its own installation: purposes, users, data, agreements, incidents |
| Platform and model providers | Their contracts with the installing organisation | Hosting, models, their own security |

The installing organisation is normally the controller of the personal data in its
installation. If someone runs the service for it, that party is a processor and needs an
agreement (GDPR Art. 28).

## 2. What the organisation decides

Fill this in before the first real user, and keep it with the installation's papers. Do
not put it in a public repository.

| # | Decision | Where it takes effect | Decided, by whom, when |
|---|---|---|---|
| 1 | The controller and its contact for data protection | `WIZARD_PRIVACY_CONTROLLER`, `WIZARD_PRIVACY_CONTACT` | |
| 2 | The lawful basis for each purpose in section 3 | `WIZARD_PRIVACY_LEGAL_BASIS` | |
| 3 | What users may enter: synthetic material only, or real personal data too | Instructions to users | |
| 4 | Whether a DPIA is needed (section 5) | Before real personal data is used | |
| 5 | Retention: sessions, accounts, backups, logs, monitoring data | `WIZARD_SESSION_RETENTION_DAYS`, the backup and purge jobs | |
| 6 | Providers and regions for hosting, sign-in and each recipient in section 3, and the agreements with them; whether users may use a key of their own | Provider contracts | |
| 7 | Who approves accounts, who are admins, who approves gates | Sign-in service, admin pages | |
| 8 | Who handles incidents (section 6) | The organisation's own incident process | |
| 9 | Who answers people's requests for their data | `session_admin` commands | |
| 10 | Who accepts the risks that remain | The organisation's risk list | |
| 11 | How users learn what the AI can and cannot do (section 7) | Instructions, training | |

## 3. What data there is

| Data | Where | Kept | Removed by |
|---|---|---|---|
| Accounts: address, name if given, groups, second factor, sign-in events | The sign-in service | As decided | An admin |
| The wizard's own record of each user: address, user id, tier, model choice, approver mark, limits and usage as amounts | Database | As decided; removing a session does not remove it | An operator |
| Sessions: messages, uploads, blueprints, packages, results | Database and session files | 90 days from the last change, unless set otherwise. **The removal has to be scheduled** | The user, `session_admin`, the scheduled removal |
| Test runs and their logs | Short-lived jobs on the platform | A short time after the run; results are kept with the session | The platform; collected logs separately |
| Audit records: who did what and when, under a pseudonym, without content | AIOps stack, if installed | 365 days unless set otherwise | The stack's scheduled purge |
| Usage data; the text of messages and files, and ratings, only if the user allows storing | AIOps stack, if installed | Logs 30 days and the wizard's traces 90 days unless set otherwise; the other periods as set in the stack | The stack's scheduled purges |
| Backups | Where the organisation keeps them | As decided | Their own period |
| Files refused by the content check, when it is in use: a record of the refusal without content; the file itself only if the user sends it for review | Database and session files | The record goes with the session, after 90 days at most. The file is kept until an admin decides, 14 days at most | The scheduled removal; the admin's decision |

These receive data from the installation:

| Recipient | What it gets | When |
|---|---|---|
| The model provider | Messages, and content of the files the agent or a test run reads | Always |
| The provider of a user's own API key | The assistant's calls: the session's messages and the documents it reads. This is under the user's own agreement with the provider, **outside the organisation's** | When the user's tier allows an own key and the user adds one |
| The transcription service | Recordings, which can hold other people's voices | When a test run or a case has a recording and the chosen service is an external one |
| The model provider's search service | Search queries. The agent is told to leave personal data out of them | When web search is on and the user's tier allows it |
| Azure AI Content Safety | Images and the text of documents, for classification | When the content check is in use |
| The sign-in service, hosting and backup storage | What the first table says is there | When someone else runs them |

How long a recipient keeps the data, and in which region, comes from its own terms: write it down
with decision 6.

Deleting a session does not reach backups, logs, audit records or monitoring data that has
already been stored. They go by their own periods. One thing has none: the monitoring stack's
[score of each blueprint version](../gaik-aiops/wp5-a1/session_scores/README.md#limits) stays
after the session's traces are removed. It holds numbers and a pseudonymised session id, no text.

The purposes to give a lawful basis for are: designing and testing a solution, security and
audit, and monitoring and improving the service. The wizard asks in each session whether its
data may be stored for monitoring. Audit records are kept with either answer.

## 4. The GDPR's principles and what the software gives

| Requirement | In the software | Left to the organisation |
|---|---|---|
| Transparency (Art. 5, 12–14) | A privacy page in Finnish and English; it says it is a draft until decisions 1 and 2 are set | Check the page's fixed text and correct what differs |
| Purpose and minimisation (Art. 5) | No message content in audit records; pseudonyms in monitoring; content there only with the user's permission; image metadata removed | Tell users what they may enter |
| Accuracy (Art. 5) | Approval gates; a review step for results; AI output marked as such | People who really review |
| Storage limitation (Art. 5) | Session removal and purge jobs | Schedule them and set the periods |
| People's rights (Art. 15–21) | A user can download and delete a session; `session_admin` lists, exports and deletes. The privacy page tells of the right to object (Art. 21); there is no function for it | Name who answers; handle objections, accounts, backups and logs too |
| Protection by default (Art. 25) and security (Art. 32) | Sign-in, ownership checks, encryption of stored content, malware scan and content check, isolated test runs, audit records | Turn them on: several are off until set. Follow the checklist in SECURITY-SETUP.md |
| Records of processing (Art. 30) | Sections 3 and 4 as input | Keep the record |
| Processors (Art. 28) and transfers (Ch. V) | The recipients in section 3 depend on settings. A user's own key is allowed unless turned off (`WIZARD_OWN_KEYS=0`); web search and the content check are off until set | Agreements, regions, a check before any change |

## 5. Impact assessment (DPIA, Art. 35)

Decide whether one is needed before real personal data is used. New technology and people
in a weak position, such as employees or students, speak for one. Special categories of data
almost always do. With synthetic material the need is small; write down the reason.

| Part of the assessment | From this project | From the organisation |
|---|---|---|
| Description of the system and its data flows | [Architecture](../implementation_layer/solution_wizard_v2/content/admin-docs/architecture.en.md), section 3 | Its own providers, regions and differences |
| Necessity and proportionality | – | Purpose, lawful basis, alternatives |
| Risks to people | The protections in SECURITY-SETUP.md | Likelihood and harm in its own use, wrong AI answers and misuse included |
| Measures and remaining risk | The guides' checklists | What was turned on, what was not and why, who accepts it |
| Consultation | – | The data protection officer; the authority if the risk stays high (Art. 36) |

## 6. Incidents

The installing organisation handles its own incidents. Agree in advance:

- who is called, and who stands in for them;
- who decides to close the service (`WIZARD_MAINTENANCE=on` on the web app) and who does it;
- who tells users and authorities. The controller reports a personal data breach to the
  authority within 72 hours of learning of it, unless a risk to people is unlikely (Art. 33),
  and tells the people concerned if the risk is high (Art. 34). Other laws, such as national
  cybersecurity law, can set shorter times;
- how what happened is recorded.

A weakness in the software itself is reported as [SECURITY.md](../SECURITY.md) says.

## 7. The EU AI Act

The wizard helps a person design a solution: it asks, proposes, drafts and generates a
prototype, and a person approves each step. It does not decide about people. **For that use
the project's own assessment is that it is neither prohibited (Art. 5) nor high-risk (Art. 6,
Annex III).** The duties to consider are transparency (Art. 50) and AI literacy (Art. 4). Each
organisation checks this for its own use, against the text in force.

**Intended purpose.** The wizard turns a description of a task into a design for a generative
AI solution: requirements, a blueprint, diagrams, documentation and a prototype package.
Every output is a draft for a person to review.

**Outside the intended purpose:**

- assessing, admitting or monitoring students;
- recruiting, assessing or allocating work to people;
- deciding on access to services, benefits or credit;
- inferring people's emotions at work or in education;
- running a generated prototype in production without an assessment of its own.

A solution designed with the wizard is a system of its own, and whoever takes it into use
assesses it. The wizard's [AI Act screening](../implementation_layer/solution_wizard/ai_act_screening/README.md)
helps with a first look; it does not decide.

| Duty | In the software | Left to the organisation |
|---|---|---|
| People know they are dealing with an AI (Art. 50(1)) | A notice in the interface and on the privacy page | Keep it when changing the interface |
| Outputs are marked in a machine-readable way (Art. 50(2)) | Packages, downloads, diagrams and exports carry a mark ([ai_marking.py](../implementation_layer/wizard_api/wizard_api/services/ai_marking.py), [ai-marking.ts](../implementation_layer/solution_wizard_v2/lib/ai-marking.ts)). Text copied from the chat does not | Tell users so |
| AI literacy (Art. 4) | – | Tell users what the agent does, that it can be wrong, that they review at the gates, and what not to upload |

An organisation that changes the wizard substantially, or offers it under its own name, can
become its provider under the Act.

## 8. When to go through this again

- before real personal data is used for the first time;
- when a provider, region, model or data flow changes;
- when a new version of the wizard changes what is stored or sent;
- after an incident;
- otherwise once a year.
