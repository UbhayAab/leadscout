# Leadscout

Leadscout is one multi-user funnel with job-search and sales modes. Each named
profile has isolated personal data, campaign settings, templates, and a local
SQLite outreach ledger. Company research remains based on public, permitted
sources, with CSV import for sources that require a human export.

## First run

The live examples use public sources and write collected company, person, and
email data outside the source tree. Install once, then run job and sales funnels:

```sh
python -m pip install -e .
leadscout run-profile example --mode job --max-companies 10 --output-dir ../leadscout-build/live3/job
leadscout run campaigns/uae-companies.yaml --max-companies 10 --output-dir ../leadscout-build/live3/uae
leadscout run campaigns/india-msme.yaml --max-companies 10 --output-dir ../leadscout-build/live3/india
```

The example job profile is broad. Edit a private profile's role, location,
remote-work, and keyword preferences to narrow its results. The sales campaigns
discover India and UAE based YC companies dynamically; no company or people
rows are bundled. Country labels alone are not treated as geography proof.
Results carry `region_evidence` from source location metadata, public page
addresses or text, phone prefixes, and country-code domains. Missing campaign
country evidence lowers the lead score.

The India campaign remains an MSME-candidate funnel, not an official
registration check. It records public signals such as Udyam or MSME mentions,
employee counts, incorporation wording such as Pvt Ltd, large-company funding
signals, and IndiaMART, TradeIndia, or Justdial listings when supplied through
permitted public sources. A small-business match uses explicit Udyam or MSME
registration wording, a stated company team size of 50 or fewer, an early-stage
funding signal, or an India business directory source, and is suppressed by
large-company signals. A page that merely markets to MSMEs does not count as
evidence that the company itself is small. These are relevance clues, not a legal
MSME classification. The live YC campaign uses YC's public India company data
and each company's public website. It evaluates a 40-company candidate pool,
then ranks the requested output count by explicit small-business evidence,
operating status, and region evidence before collecting person contacts. YC's
public company profile `Team Size` text
is parsed as an employee-count signal. The live run also checked logged-out
IndiaMART, TradeIndia, and Justdial directory pages with robots-aware GETs.
Their returned pages did not expose parseable business listing cards or
company-site links to this collector, so none of those directory records were
used. Login-gated directories are not scraped.

## Job seekers

Create a private profile, add your resume and preferences, then collect leads
from configured job sources. Run the offline example first to inspect the full
funnel without network access:

```sh
python -m pip install -e .
leadscout init alex
# edit profiles/alex/profile.yaml and profiles/alex/campaigns/job.yaml
leadscout dry-run example --mode job --max-companies 10
leadscout run-profile alex --mode job --max-companies 10
leadscout draft alex --mode job
leadscout report alex
```

`profiles/alex/data/jobs.csv` accepts a LinkedIn export or another permitted
CSV with company, website, title, description, and location columns. The
campaign supports public Greenhouse, Lever, Ashby, Workable, SmartRecruiters,
and Recruitee boards, HN Who's Hiring, the public YC directory, funding RSS,
Remote OK, Jobicy, and We Work Remotely RSS. Configure actual public board
slugs and feeds in your profile campaign. Jobicy asks clients to retain source
URLs and avoid polling more than hourly; We Work Remotely permits RSS use with
attribution. Remote OK listing output must preserve the listing link and
attribution; review its current API terms before use. [Jobicy API fair use](https://github.com/Jobicy/remote-jobs-api),
[We Work Remotely RSS](https://weworkremotely.com/remote-job-rss-feed),
[Remote OK API notes](https://www.remoteok.com/faq).

An optional relevance judge can run after deterministic profile filters with
`leadscout run-profile alex --mode job --llm-judge openai` or `anthropic`. Install
the matching optional dependency and set `LEADSCOUT_LLM_JUDGE_MODEL` plus the
provider's normal API key environment variable. Only job details and role
preferences are sent; profile contact information, resume path, signature, and
salary notes are excluded. No judge call happens unless the flag is provided.

## Sales

Sales mode uses the same company, people, and verification funnel. Add a company
CSV and your services description, then create drafts for review:

```sh
python -m pip install -e .
leadscout init studio
# edit profiles/studio/campaigns/sales.yaml and profiles/studio/services.md
leadscout dry-run example --mode sales --max-companies 10
leadscout run-profile studio --mode sales --max-companies 10
leadscout draft studio --mode sales
leadscout report studio
```

`profiles/studio/templates/sales.j2` is a Jinja2 template. The sales draft
includes an opt-out line. Generated drafts are files in the private profile
data folder and are never sent by `draft`.

## Safety before sending

Sending is disabled unless the operator explicitly runs `leadscout send NAME
--mode MODE --live`. The code accepts only addresses present in the campaign's
verification output with `deliverable` status. `catch_all` requires
`--allow-catch-all`. The default cap is 20 messages per profile per UTC day and
2 per company. A SQLite ledger prevents repeat first-contact messages across
campaigns, records suppressions, and tracks replies and bounces. A current-run
bounce breaker stops on a bounce rate above 5% or 3 failed deliveries. Sends
are spaced randomly. Follow-ups are one per message after 4 days by default,
threaded with `In-Reply-To` and `References`, and skipped if a reply or bounce
was recorded. `leadscout inbox NAME` checks IMAP for replies and DSNs.

Set SMTP and IMAP credentials only in environment variables:
`LEADSCOUT_SMTP_HOST`, `LEADSCOUT_SMTP_PORT`, `LEADSCOUT_SMTP_USER`,
`LEADSCOUT_SMTP_PASSWORD`, `LEADSCOUT_SMTP_SSL`, and matching
`LEADSCOUT_IMAP_*` values. Keep volume low, warm up sending domains, honor
suppression and opt-out requests, and check the laws that apply to sender,
recipient, source, purpose, and jurisdiction before sending. Drafts are the
review step; never use a patient-care or primary business domain for cold mail.

## Legacy campaign quickstart

```sh
python -m venv .venv
python -m pip install -e '.[test]'
leadscout run campaigns/uae-companies.yaml --max-companies 10
```

Both checked-in company campaigns use the public YC companies JSON API and
filter its location metadata at runtime. You can add a public, permitted company
seed CSV with `--seed-csv path/to/your-import.csv`. A seed CSV needs `name` and
one of `domain`, `website`, or `url`; optional columns such as `country` and
`sector` are carried through. Outputs go into the campaign's ignored `output/`
folder unless `--output-dir` is supplied.

## Stages

Each stage reads prior JSONL files in the output directory, writes its own
JSONL, and merges by stable record ID so reruns are resumable and idempotent.
`run` executes the sequence and writes `leads.csv`.

| Command | Output | Work |
| --- | --- | --- |
| `discover` | `companies.jsonl` | Reads seed/search CSV imports, the public YC directory or its published JSON API, public Hacker News hiring posts, configured public ATS boards, funding RSS feeds, CSS-configured public directories, or explicitly supplied logged-out public profile pages. |
| `crawl` | `pages.jsonl` | Fetches the homepage and linked about, contact, team, founder, leadership, press, services, and careers pages. Checks `robots.txt`, uses a configurable user agent, host delay, response-size cap, and timeout. Extracts public schema.org JobPosting records. Playwright rendering is opt-in with `--render-js` and the `render` extra. |
| `contacts` | `contacts.jsonl` | Extracts email addresses, obfuscated email text, phones, WhatsApp links, social links, and role inbox labels with source URLs. |
| `people` | `people.jsonl` | Finds public names and titles from team/about/profile cards and schema.org Person records. Maps public person emails, learns first/last-name patterns from same-company addresses, and records confidence for each candidate. Inferred addresses remain unverified until SMTP probing. |
| `verify` | `verified.jsonl` | Looks up MX, then probes SMTP recipient acceptance and a random local part for catch-all detection. Results are `deliverable`, `catch_all`, `invalid`, or `unknown`, with DNS/SMTP evidence and a per-domain cache. |
| `enrich` | `insights.jsonl` | Matches deterministic keywords by default. Optional OpenAI or Anthropic summaries use user-supplied page text and `services.md`; API keys are read only from environment variables. |
| `score` | terminal JSON | Calculates configurable points from website, contact, verification, person, insight, and target-match evidence. |
| `export` | `leads.csv` | Exports one row per company by default. Set `scoring.row_mode: person` for person rows. |
| `run` | all above | Runs all stages with campaign caps. `--max-companies`, `--output-dir`, `--seed-csv`, and optional `--render-js` override runtime inputs without changing the YAML file. |

### Discovery adapters

CSV imports are the preferred path for a directory that requires an account, is
not open to automated collection, or does not provide a clear public crawl
permission. Export search results yourself and import them with `--seed-csv`.
Do not automate login, cookies, CAPTCHA handling, or access controls.

ATS board sources accept `platform` and public `slug` entries for Greenhouse,
Lever, Ashby, Workable, SmartRecruiters, and Recruitee. Use their public board
endpoints only. The crawler identifies linked ATS hostnames on public career
pages; it does not log in or submit job forms. For CSS directory scraping, set
`url`, `item_selector`, optional `name_selector` and `link_selector`, and
`link_is_company_site` in the campaign YAML. All page fetches still pass through
the robots-aware fetcher. Funding sources accept public RSS/Atom feed URLs.
Hacker News and YC adapters read public pages/data. `public_profile_pages`
accepts exact URLs that load logged out; the adapter performs ordinary GETs and
does not create an authenticated browser session. If a profile is login-gated,
skip it and use a CSV export where allowed.

### Campaign examples

- [`campaigns/uae-companies.yaml`](campaigns/uae-companies.yaml) is for UAE
  company prospect research. It discovers UAE companies from public YC data and
  writes person-level export rows with the best sourced or inferred email.
- [`campaigns/india-msme.yaml`](campaigns/india-msme.yaml) is for India MSME
  prospect research. It discovers India startups from the public YC data. A
  company name or website does not establish MSME status; an authoritative
  classification source is required before scoring a company as a confirmed
  MSME.

The sample service description is in [`campaigns/services.md`](campaigns/services.md).
The prompt template is in [`prompts/company_insights.md`](prompts/company_insights.md).

## Email verification limits

The SMTP check sends no message. It stops after `RCPT TO` and `QUIT`, and it
uses a random address at the same domain to detect catch-all behavior. A
`deliverable` result only means the server accepted that recipient during the
probe; it does not confirm a human identity, current employment, later delivery,
or permission to contact. Use `unknown` when the network or mail server blocks
or obscures the result. **Port 25 is blocked on many networks**, including some
cloud and residential connections. In that case MX evidence can still be
recorded, while SMTP status degrades to `unknown`. No retry bypasses or proxy
rotation are built in.

## Privacy, law, and collection ethics

- Fetch public pages only. Check the site's terms and `robots.txt`, identify
  your collector with a user agent, keep the configured delay, and stop on
  blocks, access controls, or unclear permission. A robots allowance is not a
  legal permission grant.
- Minimize personal data. A named person's business email or phone can still be
  personal data. Keep a source URL and purpose, set a retention period, correct
  or delete records when appropriate, and honor applicable access, objection,
  and deletion rights.
- **GDPR:** determine whether the law applies, document a lawful basis and
  purpose, provide required transparency, minimize fields, protect the data,
  and support individual rights. The European Commission explains the rules
  for [businesses](https://commission.europa.eu/law/law-topic/data-protection/information-business-and-organisations_en)
  and their [scope](https://commission.europa.eu/law/law-topic/data-protection/information-business-and-organisations/application-gdpr_en).
- **India DPDP:** check the Digital Personal Data Protection Act, 2023, the
  2025 Rules, commencement notifications, and current guidance for the relevant
  processing. The Ministry publishes the [Act and current implementation
  materials](https://www.meity.gov.in/documents/act-and-policies/digital-personal-data-protection-rules-2025-gDOxUjMtQWa).
- **UAE PDPL:** check the federal Personal Data Protection Law, current
  regulations, cross-border requirements, and any applicable free-zone rules.
  The [UAE government overview](https://u.ae/en/about-the-uae/digital-uae/data/data-protection-laws)
  summarizes the federal framework and links to the law.
- **CAN-SPAM:** if a user later uses a list for US commercial email, the
  [FTC business guide](https://www.ftc.gov/business-guidance/resources/can-spam-act-compliance-guide-business)
  describes requirements such as accurate headers, non-deceptive subjects,
  identification, a postal address, and an opt-out mechanism. Leadscout itself
  does not provide that sending workflow.
- These notes are a starting checklist, not legal advice. Rules depend on
  source, location, purpose, recipients, and processing context. Get qualified
  advice before operational use.

## Development

```sh
python -m pip install -e '.[test]'
pytest -q
```

Tests use recorded fictional fixtures and do not access the network. Optional
provider SDKs and Playwright are not installed by the base package.
