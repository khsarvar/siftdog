# Make Siftdog the only door to the web

Let the sandbox your agent runs in reach one host, Siftdog, and let Siftdog reach the web. The
agent can still search and read pages, under its key's rules, with
[leak checks](../README.md#leak-checks) and an [audit record](../README.md#audit-log) of each call.

Three things are the same everywhere:

- **Siftdog runs outside the sandbox.** Hosted sandboxes (E2B, Vercel, Cloudflare, GitHub) need it
  at a public hostname with HTTPS: put a TLS proxy in front, give every agent its own key, and set
  `MCP_ALLOWED_HOSTS=search.example.com` if agents use `/mcp`.
- **The model's API is a second door** when the agent itself runs inside the sandbox. Allow that
  host too, and nothing else.
- **Check it from inside.** The first command should fail, the second should work:

  ```bash
  curl -m 5 https://example.com
  curl https://search.example.com/health
  ```

Settings below are from each product's documentation in December 2026. The Docker Compose setup is
the one we run ourselves, in [`examples/only-door`](../examples/only-door/README.md); tell us in an
issue if another has changed.

## Docker Compose

An `internal` network has no route out. Put the agent on it, and Siftdog on it and the default
network: see the README's
[example](../README.md#make-it-the-only-door), or run the
[demo](../examples/only-door/README.md).

## Claude Code

The sandbox covers shell commands only. Claude's own WebFetch and WebSearch, and MCP servers, run
outside it, so deny those two and add Siftdog's tools instead. In `settings.json`:

```json
{
  "permissions": { "deny": ["WebFetch", "WebSearch"] },
  "sandbox": {
    "enabled": true,
    "failIfUnavailable": true,
    "allowUnsandboxedCommands": false,
    "network": { "allowedDomains": ["search.example.com"], "strictAllowlist": true }
  }
}
```

```bash
claude mcp add --transport http siftdog https://search.example.com/mcp \
  --header "Authorization: Bearer $SIFTDOG_KEY"
```

`strictAllowlist` refuses other hosts instead of asking. To keep a repository or user from loosening
this, put the settings in managed settings with `"allowManagedDomainsOnly": true`. Any other MCP
server you add is another door: it isn't sandboxed. Docs:
[setup](https://code.claude.com/docs/en/sandbox-setup),
[what is covered](https://code.claude.com/docs/en/sandbox-reference),
[managed settings](https://code.claude.com/docs/en/sandbox-admin-config).

## Docker Sandboxes

```bash
sbx policy init deny-all                           # `sbx policy reset` first if one is set
sbx policy allow network search.example.com
sbx policy allow network api.anthropic.com         # the model your agent uses
sbx policy log my-sandbox                          # what was refused
```

The policy covers the sandbox's network, not MCP servers registered with Docker. The docs don't say
how a sandbox reaches a service on the host machine, so use a hostname. Docs:
[network rules](https://docs.docker.com/ai-governance/local/network-rules/).

## E2B

```python
sandbox = Sandbox.create(
    network={
        "allow_out": ["search.example.com"],
        "deny_out": lambda ctx: [ctx.all_traffic],
    }
)
```

Allowing a domain also opens **all traffic to `8.8.8.8`**, for DNS, which leaves a way to send data
out in DNS lookups. In JavaScript, `dnsServers: []` closes it; then put Siftdog's address in the
sandbox's `/etc/hosts`. Domains are matched by TLS server name, so on a shared CDN address other
sites may be reachable too: give Siftdog its own address. Docs:
[internet access](https://docs.e2b.dev/sandbox/internet-access).

## Vercel Sandbox

Vercel can add the key on the way out, so code in the sandbox never sees it:

```ts
const sandbox = await Sandbox.create({
  networkPolicy: {
    allow: {
      "search.example.com": [
        { transform: [{ headers: { Authorization: `Bearer ${process.env.SIFTDOG_KEY}` } }] },
      ],
    },
  },
});
```

The default is to allow everything, so set the policy at creation. Siftdog must be on HTTPS: plain
HTTP can't be allowed by name. Requests pass through Vercel's own certificate authority, which is
how the header is added. Docs: [firewall](https://vercel.com/docs/sandbox/concepts/firewall).

## Cloudflare Containers and Sandboxes

Start the container with `enableInternet: false` and intercept only Siftdog's host. The handler
checks the address again, because the request's `Host` header is under the container's control, and
adds the key:

```ts
export class ToSiftdog extends WorkerEntrypoint<Env> {
  async fetch(request: Request) {
    const url = new URL(request.url);
    if (url.hostname !== "search.example.com" || url.protocol !== "https:") {
      return new Response("blocked", { status: 403 });
    }
    const headers = new Headers(request.headers);
    headers.set("Authorization", `Bearer ${this.env.SIFTDOG_KEY}`);
    return fetch(new Request(request, { headers, redirect: "manual" }));
  }
}

// where the container is started
await container.interceptOutboundHttps("search.example.com", this.ctx.exports.ToSiftdog);
container.start({ image, enableInternet: false });
```

The container must trust `/etc/cloudflare/certs/cloudflare-containers-ca.crt`. Docs:
[outbound traffic](https://developers.cloudflare.com/containers/configuration/outbound-traffic/).

## GitHub Copilot cloud agent

1. Settings → Copilot → Internet access: turn the recommended allowlist off, keep the firewall on,
   and add `search.example.com` to the custom allowlist.
2. Settings → Secrets and variables → Agents: add `COPILOT_MCP_SIFTDOG_AUTH` with the value
   `Bearer siftdog_...` (the `COPILOT_MCP_` prefix is required).
3. Settings → Copilot → MCP servers:

   ```json
   {
     "mcpServers": {
       "siftdog": {
         "type": "http",
         "url": "https://search.example.com/mcp",
         "tools": ["*"],
         "headers": { "Authorization": "$COPILOT_MCP_SIFTDOG_AUTH" }
       }
     }
   }
   ```

The firewall applies to what the agent runs in its shell, not to other MCP servers or setup steps,
so don't add an MCP server that can reach the web. Docs:
[firewall](https://docs.github.com/en/copilot/how-tos/use-copilot-agents/cloud-agent/customize-the-agent-firewall),
[MCP servers](https://docs.github.com/en/copilot/how-tos/copilot-on-github/customize-copilot/configure-mcp-servers).
