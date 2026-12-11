# Performance compared with other gateways

How many requests a second can the gateway sustain, and how does that compare
with other open-source gateways doing the same job? We ran it against Envoy,
agentgateway, Kong and LiteLLM's proxy on the same machines, under the same
rules, with a harness anyone can rerun ([`perf/compare/`](https://github.com/agentanywhere/agentanywhere-universal-gateway/tree/main/perf/compare)).
A plain nginx reverse proxy that only checks a key shows how fast these machines
can proxy at all.

**In short:** with a key check and a per-key rate limit on every request, the
data plane sustained about twice what Envoy and agentgateway did on one, two and
three cores, and the Docker image as shipped was ahead of both. At ordinary load
every gateway except LiteLLM answered within about 2 ms at p99.

![Sustained requests per second for each gateway on one, two and three cores](../img/benchmarks-sustained.svg)

## Results

Highest sustained requests per second, every gateway checking an API key and
counting each request against a per-key rate limit:

| Gateway | 1 core | 2 cores | 3 cores |
|---|---:|---:|---:|
| **AgentAnywhere data plane** | **14,293** | **21,736** | **30,750** |
| **AgentAnywhere Docker image** | **8,173** | **16,436** | **26,740** |
| Envoy 1.40.2 | 7,107 | 10,054 | 15,290 |
| agentgateway 1.7.0 | 7,107 | 10,054 | 15,290 |
| Kong Gateway 3.9.5 (open source) | 3,985 | 3,465 to 6,482 (see below) | 10,054 |
| LiteLLM 1.112.2, pass-through endpoint | 59 | 77 | 133 |
| LiteLLM 1.112.2, chat completions | 55 | 72 | 116 |
| nginx 1.24, key check only (no rate limit) | 26,596 | 35,172 | 46,514 |

- **AgentAnywhere data plane:** the Rust data plane pinned to the cores in the
  column; the Python control plane (admin API, console, the snapshot the data
  plane reads) on another core, off the request path.
- **AgentAnywhere Docker image:** the published image with default settings,
  the whole container pinned to the cores in the column, so the data plane and
  the Python control plane share them.

Envoy and agentgateway show the same figures because rates rise in 15% steps
and both passed the same steps. Pushed past them, agentgateway answered about 5%
more requests than Envoy (on one core, about 7,300 a second against 6,900).

**Kong on two cores** with its rate-limiting plugin varied between runs: 3,465
in the run the table comes from, then 3,985 and 6,482 in two reruns on a second
fleet of the same machines. In the lower runs its p99 latency passed 100 ms with
its cores only 50 to 75% busy; in the highest it ran out of CPU first. Without
the plugin it sustained 9,857 on two cores.

### Latency at ordinary load

At 1,000 requests a second on two cores:

| Gateway | p50 (ms) | p99 (ms) |
|---|---:|---:|
| AgentAnywhere data plane | 0.38 | 1.98 |
| AgentAnywhere Docker image | 0.42 | 1.93 |
| Envoy | 0.48 | 2.08 |
| agentgateway | 0.46 | 1.25 |
| Kong | 0.98 | 5.68 |
| nginx, key check only | 0.36 | 1.64 |

LiteLLM's proxy was measured at 20 requests a second: p50 about 19 ms.

### What the rate limit costs

On one core without rate limits, Envoy and agentgateway each sustained 7,603 and
Kong 6,181. Envoy's and agentgateway's limits cost them little. Kong's
rate-limiting plugin about tripled its CPU per request (at 1,000 requests a
second, from 17% of a core to between 50 and 77%), whether the limit was
100,000 or a billion requests a minute.

## How it was measured

- **Machines:** Azure Central India, in one proximity placement group.
  - Gateway: Standard_F4s_v2 (Intel Xeon Platinum 8272CL, 2.6 GHz).
  - Backend: Standard_F2s_v2 running nginx, returning a fixed 11-byte JSON body
    (and a fixed completion for chat requests). It has room for every gateway's
    connections (`worker_connections 16384`, `worker_rlimit_nofile 65536`,
    keep-alive connections not recycled), so the backend never sets the result.
  - Load generator: Standard_F8s_v2 with vegeta 12.12, which sustains 50,000
    requests a second against the backend directly.
- **The same rules for every gateway:** pinned with `taskset` or
  `--cpuset-cpus` to the same cores, one worker or thread per core, port 8000,
  the same backend, and an API key required on every request. Before each run
  the harness checks that the target refuses a request without the key.
- **The same rate limit for every gateway:** each counts every request against
  a per-key limit (Envoy's local rate limit filter, agentgateway's
  `localRateLimit` keyed on the API key, Kong's `rate-limiting` plugin with the
  local policy, the gateway's own per-key limit). The limit is set far above any
  rate in a run, so every request is counted and none is refused. nginx checks
  the key only.
- **Open-loop load:** a constant rate whatever the gateway does, so a slow
  gateway shows up as latency and errors, not as a politer client.
- **Sustained:** after a 5-second warm-up, at most 0.1% errors, at least 97% of
  the rate answered, and p99 at most 100 ms over 25 seconds. Rates rise in 15%
  steps; a rate that fails is run once more before it counts.
- **Versions:** AgentAnywhere 0.10.1's code (main at `1176eb0`, before the
  version number changed; the release adds nothing to the gateway itself), Envoy 1.40.2 (release binary), agentgateway 1.7.0 (release binary;
  admin and stats listeners off, logging at warn), Kong Gateway 3.9.5 (the
  `kong:3.9.5` image, DB-less, `key-auth` with one consumer), LiteLLM 1.112.2
  (`litellm[proxy]`, master key), nginx 1.24 (a key check with a `map`,
  keep-alive to the backend).
- **When:** 6 and 7 December 2026 on one fleet; the Kong reruns on 11 December on
  a second fleet of the same machine sizes.

## Read it fairly

- **The gateways do different amounts of work.** nginx compares one header with
  a key and proxies. Envoy matches the header exactly and counts the request.
  agentgateway and Kong look the key up and count the request. AgentAnywhere
  looks the key up and applies its rate limit, path scopes, IP rules, policies
  and tenant quotas, and records metrics and the request log for every request.
- **LiteLLM is an LLM proxy, not a general gateway.** Its pass-through and chat
  paths run cost tracking and model routing that the others do not. It is here
  because it is a common choice in front of LLM backends.
- **Results vary between runs** by several per cent, and more for Kong on two
  cores. On a fleet of the same size measured the day before, the data plane
  sustained 33,056 on three cores. Compare numbers from the same run only;
  every number in the tables comes from one run, except Kong's reruns.
- **This measures per-request overhead:** one host, one backend, small bodies,
  plain HTTP/1.1. It says nothing about large payloads, TLS, streaming, MCP or
  other protocols, or many backends. The data plane's
  [known gaps](https://github.com/agentanywhere/agentanywhere-universal-gateway/blob/main/dataplane/README.md#known-gaps)
  include that its MCP, A2A, AG-UI and ACP paths have not been benchmarked.
- **nginx is ahead of every gateway.** It does the least; the gap is the cost
  of being a gateway rather than a proxy.

## Rerun it

[`perf/compare/README.md`](https://github.com/agentanywhere/agentanywhere-universal-gateway/blob/main/perf/compare/README.md)
sets up the three hosts and the backend, and runs every target with one command.
To measure your own set-up instead, see [Test performance](../how-to/performance-testing.md).
