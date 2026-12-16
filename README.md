# Leadscout

Leadscout builds B2B company prospect lists from public sources. It discovers
companies, crawls allowed public website pages, extracts business contact
details, finds people and titles, records evidence-backed size signals, checks
email-domain and SMTP recipient responses, summarizes company context, scores
records, and exports a CSV.

It is research and list-building software. It has no email delivery, application,
or outreach feature. SMTP verification ends after a recipient probe and server
close. It does not transmit a message body.

## Quickstart

```sh
python -m venv .venv
python -m pip install -e '.[test]'
leadscout run campaigns/uae-companies.yaml --max-companies 10
```

The checked-in campaign CSVs contain fictional template rows using reserved
example domains. Replace them with your public, permitted company seed CSV, or
pass `--seed-csv path/to/your-import.csv`. A seed CSV needs `name` and one of
`domain`, `website`, or `url`; optional columns such as `country` and `sector`
are carried through. Outputs go into the campaign's ignored `output/` folder.

## Stages

Each stage reads prior JSONL files in the output directory, writes its own
JSONL, and merges by stable record ID so reruns are resumable and idempotent.
`run` executes the sequence and writes `leads.csv`.

| Command | Output | Work |
| --- | --- | --- |
| `discover` | `companies.jsonl` | Reads seed/search CSV imports, the public YC directory, public Hacker News hiring posts, configured public ATS boards, funding RSS feeds, CSS-configured public directories, or explicitly supplied logged-out public profile pages. |
| `crawl` | `pages.jsonl` | Fetches the homepage and linked about, contact, team, services, and careers pages. Checks `robots.txt`, uses a configurable user agent, host delay, response-size cap, and timeout. Playwright rendering is opt-in with `--render-js` and the `render` extra. |
| `contacts` | `contacts.jsonl` | Extracts email addresses, obfuscated email text, phones, WhatsApp links, social links, and role inbox labels with source URLs. |
| `people` | `people.jsonl` | Finds public names and titles in team/about content and emits email-pattern candidates only when a same-domain address supplies a pattern. Inferred addresses remain explicitly unverified. |
| `verify` | `verified.jsonl` | Looks up MX, then probes SMTP recipient acceptance and a random local part for catch-all detection. Results are `deliverable`, `catch_all`, `rejected`, or `unknown`, with DNS/SMTP evidence and a per-domain cache. |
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
  company prospect research. Replace the fictional seed rows with a public
  company list, then validate region, sector, and contact-use requirements.
- [`campaigns/india-msme.yaml`](campaigns/india-msme.yaml) is for India MSME
  prospect research. A company name or website does not establish MSME status;
  import and retain an authoritative classification source before scoring it as
  a confirmed MSME.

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
