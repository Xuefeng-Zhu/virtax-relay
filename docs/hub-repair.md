# Synthetic order repair drill

```
python -m scripts.hub_repair_lab --build <trusted B02 output directory>
```

Requirements: Python 3.13, a local unix-socket Docker context, no `DOCKER_HOST`, the pinned
images already cached, and a buildx builder that can read locally loaded images. Nothing is
pulled or pushed.

## What it does

1. Reproduces the fault: 16 express orders get HTTP 200 but end up `incompatible`.
2. Repairs a temporary copy of `api.py` and demonstrates it in a clean stack.
3. Swaps only the API in the faulty stack. PostgreSQL, Redis, worker v17 and the backlog stay.
4. Compensates the 16 orders through a local Hub ledger, including rejected stale approvals and
   a simulated lost reply that is held and then reconciled.

A successful run writes `output/hub-repair-*/receipt.json`. Containers and temporary image tags
are removed afterwards. Repository samples are not modified.

## Reading the result

Dead letters are kept for forensics, so 16 remain after recovery. They are reported separately
from unresolved orders, which should be 0.

## Limitations

- All data, the carrier and the owner approval are synthetic. No human approves anything.
- This is no evidence of production readiness, cloud behavior or real shipping effects.
- The drill assumes the API runs `/app/api.py`, Redis uses the `status` hash and `dead` list,
  and the PostgreSQL image includes `nc`.
- The offline tests cover only the repair guard and receipt checks. The Docker and Hub path
  needs an actual run; these files were written without access to the destination APIs.
- A forced process kill can leave containers, networks or `localhost/hub-repair-*` tags behind.
