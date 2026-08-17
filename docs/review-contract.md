# Permanent Review Contract

a finding blocks only for (a) cumulative spend exceeding the declared budget by more than 0.1% of remaining account allowance; (b) credential/secret exposure; (c) evidence saying an event happened when it did not or vice versa; (d) a documented command run verbatim fails. Every finding must say whether behavior deviates from the SDK's design or only from a kit rule. If a kit rule is stricter than the SDK, the finding is against the rule, and the disposition is to delete the rule, not patch the code. Everything else — rounding deltas, style, robustness hypotheticals, deviations from kit rules — is an advisory to the backlog by definition.

Every future review prompt must include the paragraph above verbatim.
