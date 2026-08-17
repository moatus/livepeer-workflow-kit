# Self-Hosted Vision Development Gate

This non-authoritative T1 gate exercises one small generated image against an
already-running vision service configured through `runners.toml`.

```bash
python3 scripts/run_self_hosted_vision_evidence.py
python3 gates/development/self-hosted-vision/run.py --json
```

The producer never starts Docker. Evidence must identify one operation, one
image, and one work unit and must explicitly report:

- `provider: runner`
- `paid: false`
- `t2_eligible: false`
- `paid_t2_satisfied: false`
- `authoritative_phase_gate: false`
- `external_livepeer_network: false`

This gate proves the bounded development integration only. It cannot satisfy
paid Livepeer discovery, routing, settlement, or any roadmap phase gate.
