# Decision 032 — Platform Media Resolution

Date: 2026-08-25

## Status

Accepted.

## Context

`docs/specifications/007-platform-media-resolution.md` proposes optional
resolution of public platform page URLs, such as YouTube and Twitch pages, into
the kit's existing finite-file and synchronized-media source paths. The
specification explicitly requires this decision before implementation because
platform resolution can easily blur workflow ownership, source policy,
credential handling, and public-output boundaries if it is treated as another
workflow runtime or as a generic extractor surface.

The existing product boundary remains stock Roboflow execution plus additive
Livepeer blocks. Decision 028 keeps core `stream` as a thin video-only stock
`InferencePipeline` host, and Decision 029 keeps synchronized A/V coordination
inside an optional application above the core.

## Decision

Authorize the Platform Media Resolution Specification
(`docs/specifications/007-platform-media-resolution.md`) as the
platform-media resolution plan, limited to its single-adapter, `yt-dlp`-only
V1 boundary.

Specification 007 extends the synchronized-media contracts adopted by Decision
029 and `docs/specifications/005-synchronized-media-ingress.md`; those
contracts remain the owning A/V composition boundary.

V1 may add exactly one `PlatformUrlAdapter` to the existing
`SourceAdapterRegistry`, ordered before the generic HTTP adapter and after
existing direct scheme/local adapters. Registry order determines precedence.
The implementation must not add a second resolver registry, an HTTP page
sniffer, a custom extractor system, or another source-selection mechanism.

V1 may add one optional runtime extra named `platform`, with `yt-dlp` as the
only platform resolver backend. The base installation, direct media sources,
native-only workflows, and core `run` and `stream` behavior must remain
unchanged when the extra is installed or absent. Streamlink, browser-cookie
flows, authenticated/private platform media, and arbitrary resolver arguments
are not authorized by this decision.

Platform resolution is source acquisition only. It is not a Roboflow workflow
block, Livepeer capability, third workflow host, alternate runtime, provider
branch, daemon, durable source-session store, or application recipe. The core
must not import the optional live-media application, and the optional
application must compose existing core media and workflow contracts rather than
replace them.

Workflow JSON remains workflow-only. It must not contain platform names,
resolver selection, acquisition mode, rendition policy, credentials, cookies,
headers, lifecycle options, or resolved URLs. Source policy stays in
application/runtime configuration and in explicit source-resolution operations.

Resolved signed URLs, query tokens, request headers, backend extraction
objects, credential locations, and sensitive exception text must remain private
process state. Public CLI output, events, errors, hashes, persisted plans, and
tests may expose only sanitized caller source identity, stable error codes, and
sanitized candidate metadata.

Automated tests for this work must remain hermetic and must not call YouTube,
Twitch, or another public platform. Public-platform verification is required,
and is performed only as an explicit manual step using caller-owned public
content and no committed credentials. Static workflow validation remains
network-free and must not import or construct the resolver backend.

This decision does not authorize product-code implementation beyond the
phased work described by Specification 007, edits under `references/`, paid or
live pytest calls, workflow-runtime changes, or changes to the closed
`RunLimits` inventory.

## Consequences

Decision 032 satisfies Specification 007's phase-0 authorization requirement.
Implementation can proceed in small phases while preserving direct/native
parity, stock Roboflow workflow ownership, optional dependency isolation, and
privacy constraints around resolved media state.
