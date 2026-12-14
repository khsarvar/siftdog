# Stewardship

Siftdog is open source under the [MIT License](LICENSE). This page says what will stay that way,
what might one day be paid, and how to ask about support.

## The promise

- **The server is MIT and will stay MIT.** Everything in this repository is MIT licensed, in
  every release, and won't be relicensed.
- **No limits.** The MIT server has no caps on agents, keys, requests, replicas or instances,
  and none will be added.
- **Nothing free moves to paid.** What ships in the MIT server stays in it. Anything paid can
  only add to it.
- **No phone-home.** The server contacts only the search provider you configure, the pages your
  agents ask for, and Anthropic if you turn on `include_answer` with your own credentials. There
  is no telemetry, no update check and no account, and nothing Siftdog publishes later, free or
  paid, will add them.
- **Security fixes reach the free server first.** They ship in the latest free release, as
  [SECURITY.md](SECURITY.md) describes, never later than in anything paid.
- **No contributor license agreement.** What you contribute is MIT, like the rest.

## What stays free, and what might be paid

The rule: **anything that protects an agent is free. Anything that helps an organization prove
what its agents did, or run Siftdog as shared infrastructure for many teams, may be paid.**

Free in the MIT server, for good:

- search, extract, crawl and map, the Tavily-compatible API and the MCP server
- every search provider Siftdog supports
- per-key policies: domains, endpoints, answers, rate limits and crawl size
- the guards against reaching internal addresses, and the fail-closed defaults
- hidden-content cleaning, including future improvements
- the JSON audit log, with a hash of every page returned

Nothing is paid today. If Siftdog ever sells features, they will be for organizations, such as
agent keys tied to your identity provider, audit records a third party can verify, or rate
limits shared across replicas. They will:

- be listed in this file;
- live in a separate package, built on extension points anyone can use;
- move into the free server once every user needs them.

## Support and pricing

Siftdog is built and maintained by Sarvar ([@khsarvar](https://github.com/khsarvar)). If your
organization wants support, help with a security review, or a say in what gets built for teams,
email [hello@siftdog.com](mailto:hello@siftdog.com) to ask about pricing.
