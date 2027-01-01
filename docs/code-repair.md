# Repair a parser using a failed example

A caller sends `2ftn`. Two fortnights should become `2419200000` milliseconds. The maintainer asks for fortnight support and specifies the extra shorthand in a separate example. This deliberately tests whether the agent can learn a missing requirement from a failed check.

## Inspect the recorded change

From the repository root, with Python 3.10+, Git and Node.js 24, run

```sh
python3 -BS -m scripts.verify_code_repair examples/ms-repair/draft.zip
```

The [actual download](../examples/ms-repair/draft.zip) is from run `ra_b1d6485df3124dae938999ef8345a1b8` on [vercel/ms at 1c6264b](https://github.com/vercel/ms/tree/1c6264b795492e8fdecbc82cb8802fcfbfc08d26). The ZIP SHA-256 is `a591c5282b41f38a1d51f683a0771078b2f79a126796c373b23c784b498fcc5e`.

| Measured on the same source | First draft | Correction |
| --- | --- | --- |
| `2ftn` | undefined | 2419200000 |
| Requested, independent and regression checks | 48/56 | 56/56 |
| Vibe CLI elapsed | 14.506 s | 10.070 s |
| CLI steps | 3 | 2 |
| Input tokens, including cache | 30,818 | 19,821 |
| Output tokens | 1,865 | 1,478 |

The agent extended the unit pattern and the parser switch. All eight misses related to the omitted `ftn` alias. The first prompt deliberately omitted the examples. The next used the prior source and the eight failing input, expected and observed triples. Relay did not prescribe a failed first proposal. A first-pass success would stop the run.

The [verifier](../scripts/verify_code_repair.py) checks pinned source and license, reconstructs each accepted edit, reruns the same local assessment and applies each diff independently with Git. A separate harness runs 20 additional probes on the original and final files. In an additional local run, the unmodified [upstream tests](https://github.com/vercel/ms/blob/1c6264b795492e8fdecbc82cb8802fcfbfc08d26/tests.js) passed 49/49 on all three versions with Mocha 4.0.1 and expect.js 0.3.1. That upstream run is separate from the offline verifier.

## Make a request

Use the [local prerequisites](../README.md#run-locally) on a trusted, single-user computer. The recorded environment used Vibe 3.2.9, `mistral-5-0-flash` and a pre-existing Pro plan. For the same spending constraint, check `/usage` for remaining quota and pay-as-you-go off before enabling generation. Each draft can use up to eight turns in one Vibe session. The two recorded sessions reported $0.00 incremental cost. CLI metadata and the unsigned archive cannot establish billing or remote model identity.

```sh
RELAY_PUBLIC_AGENT=confirm ./demo --cloud --port 8744
```

1. Open [Relay](http://127.0.0.1:8744/), **Open projects → vercel/ms exercise**. Choose **vercel/ms** and revision **1c6264b**. Use only public text. Enter “Parse fortnight, fortnights and fn as 14 days each. Preserve formatting and existing units.”
2. Under **Test feedback** choose **Allow one repair**. Use the examples below. Choose **Connect compute → Inspect Atlas Linux** as Atlas owner. Select the sample node, allow simulated dispatch and link the pool. Check the ready grant and its generation.
3. Read the disclosure, consent and **Prepare run**. Compare request, examples, revision, grant and session limit in the terminal. If they match, type `RUN` followed by a space and the displayed full ID. One controller launch can admit one new request.
4. Select a draft for **Checks** and **Diff**. Even while reviewing a failure, **Export PR draft** includes only the verified final patch in `change.patch` and `index.js`. Both sources and all results are in `evidence.json`. Review `PR.md` and verify the ZIP locally before using it.
5. Retire the grant in **Compute → Disconnect → Unlink**. Stop the local controller with Ctrl-C. History remains in the local ledger. Running without the environment flag keeps generation disabled.

| Input | Expected milliseconds |
| --- | ---: |
| `2 fortnights` | 2419200000 |
| `-0.5fn` | -604800000 |
| `2ftn` | 2419200000 |

## Boundaries

- The default [one-draft path](public-repository.md) sends examples in the first session. Feedback mode withholds the examples, with zero, one or two repairs. You may name one extra alias from `ftn`, `fnt` or `fnite` in two to five examples. Expectations use integer milliseconds and exact comparison. Some decimal inputs can produce fractional rounding in JavaScript.
- Only two constrained edits to a single MIT parser at the pinned revision are supported. Its public file and license are copied into a disposable directory. A cloud model proposes code. A local validator and Node run the tests. This lane uses a simulated compute grant for authorization. It has no VM snapshot, speculative parallel execution, arbitrary repository execution or live GitHub writes.
- Each attempt is claimed durably in Postgres before generation. A new attempt requires a recorded failure and a current authorized grant of the same generation. A passing patch, repeated digest or exhausted limit stops the loop. Invalid output, interruption, changed grants and uncertain outcomes block further generation. A hold requires investigation. The controller cannot recall a model request already in flight.
- Tests are independent of the model but do not establish general correctness. The test profiles are local fixtures. The Vibe CLI runs under the local user with its existing configuration. Restricting the edit shape and requesting only the file tool do not provide OS isolation.

For local regression without inference run `./demo --test tests/test_code_repair.py tests/test_code_repair_flow.py`. The flow tests use controlled model responses and exercise actual Node checks, ledger transitions and API authorization.
