# V2.6: approved review and post-intervention monitoring

The local Outcomes ledger registers only current, independently reverified
proposals from the trusted audit route. It records a proposal digest, source
incident, tenant/persona and analyst. A different person must approve or reject
the review. The ledger does not perform any intervention. An authorized operator
may subsequently enter the externally observed intervention and pre/post
treatment and comparator counts (lost cents / at-risk cents), availability
time and provenance. It rejects duplicate observations and invalid time windows,
denominators, out-of-scope actions, missing approval and unverified proposals.

The reported adjusted change is (treatment post minus pre) minus (comparator
post minus pre). Lower loss ratio is favorable. This is a descriptive
difference-in-differences contrast; parallel trends, confounding, selection,
uncertainty and counterfactual validity are not established. It is not causal
attribution or verified business uplift. Synthetic and analyst-observed
sources are labeled separately. Outcomes are not passed back into current
incident diagnosis and are unavailable before their observation timestamp.

See tests/test_outcomes_v26.py for a reproducible synthetic lifecycle (including
a -7 percentage-point adjusted contrast from explicitly manufactured counts).
No real intervention or customer outcome was observed. Local identity/time and
audit inputs remain trusted; production authentication and real connector
validation remain necessary. Confidence calibration requires independent
labels and model probabilities; V2.4 intentionally does not emit confidence.
