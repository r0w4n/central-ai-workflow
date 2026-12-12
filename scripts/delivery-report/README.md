# Delivery reporting scripts

- `delivery-status.sh` is the stable interface invoked by the
  `.github/actions/delivery-status` composite action from trusted workflow
  stages. It reads the native GitHub execution context and no-ops when no pull
  request exists.
- `report.py` merges bounded operational records into one sticky pull-request
  comment. It supports explicit stage transitions and authoritative
  reconciliation of a workflow run's jobs. It never dispatches work, merges,
  invokes a model or touches authoritative review/revision/remediation records.
- `test-delivery-status.sh` exercises the shell interface offline.

See [deterministic delivery reporting](../../docs/delivery-reporting.md) for
the state model, security constraints, coverage and known gaps.
