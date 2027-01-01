"""Tightly scoped TSX patch for the AddToCartButton quantity guard.

Public contract:
  coding_prompt(text, issue, previous=None)
      Returns a JSON-only prompt asking a coding agent to write the TypeScript
      body of feedback(current: number, quantity: number, maximum: number): string
      as {"body": "..."}.
  patch(text, body)
      Validates the agent-supplied body with the backend validator
      (scripts/shop-guard.cjs), verifies sha256(text), splices the body verbatim
      into a module-level feedback function and wires it into the public source
      with fixed single-occurrence replacements. Returns the full patched TSX
      string ending with a newline.
"""

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

EXPECTED_SHA256 = "6f0842d9d61c25d14a038a0a54c81cc4dd1bf5b17dec21f02a1df504c875b325"

FEEDBACK_HEADER = "function feedback(current: number, quantity: number, maximum: number): string {"

COMPONENT_DOC_COMMENT = (
    "/** Adds a product to the cart and briefly confirms it, visually and for screen readers. */"
)


def coding_prompt(text, issue, previous=None):
    """Build the JSON-only prompt for the coding agent."""
    prompt = {
        "task": (
            "You are a coding agent. Write the TypeScript body of the function "
            "feedback(current: number, quantity: number, maximum: number): string "
            "for the AddToCartButton source given in 'source', implementing the "
            "QA issue given in 'issue'."
        ),
        "response_format": (
            "Respond with JSON only, no markdown, no code fences, no explanation: "
            '{"body": "..."} where "body" is the exact TypeScript source that goes '
            "between the function braces, nothing else."
        ),
        "body_constraints": [
            "At most 3 simple const arithmetic locals.",
            "Then a single if with a simple numeric comparison that returns a "
            "template literal using maximum and maximum - current, with no markup.",
            'Then a final return "";',
            "No comments, no functions, no calls, no type annotations.",
            "Only the identifiers current, quantity, maximum and simple new const "
            "identifiers may appear.",
            "Arithmetic + and - only; no logical operators.",
            "At most 500 ASCII characters; no code fences.",
        ],
        "message_semantics": [
            "The message must include the words 'max' and 'remaining'.",
            "The numeric maximum must appear immediately after 'max '.",
            "The numeric remaining (maximum - current) must appear immediately before ' remaining'.",
            "The quantity is refused: the whole excessive addition must be "
            "rejected, with no clipped additions.",
            "No message on a valid addition; return an empty string then.",
            "Use the exact value, then a space then the word remaining. Use ASCII punctuation.",
        ],
        "issue": issue,
        "source": text,
    }
    if previous is not None:
        prompt["previous_feedback"] = previous
    return json.dumps(prompt, indent=2, sort_keys=True)


class RejectedEdit(ValueError):
    """An authored proposal failed a deterministic source or quantity check."""


def _validate_body(body):
    """Run the backend validator; require success and stdout stripped == OK."""
    if not isinstance(body, str) or not 0 < len(body) <= 500:
        raise RejectedEdit("invalid body")
    result = subprocess.run(
        [shutil.which("node"), str(Path(__file__).resolve().parents[1] / "scripts" / "shop-guard.cjs")],
        input=body,
        text=True,
        capture_output=True,
        timeout=6,
        env={"PATH": os.environ["PATH"]},
    )
    if result.returncode != 0 or result.stdout.strip() != "OK":
        if result.returncode == 1 and "Error: shop-guard: " in result.stderr:
            raise RejectedEdit("Edit failed syntax or quantity checks")
        raise RuntimeError("The TypeScript checker is unavailable")


def _verify_source(text):
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if digest != EXPECTED_SHA256:
        raise ValueError("sha256(text) mismatch: got %s, expected %s" % (digest, EXPECTED_SHA256))


def _replace_once(text, old, new):
    count = text.count(old)
    if count != 1:
        raise ValueError("anchor must occur exactly once, found %d: %r" % (count, old))
    return text.replace(old, new, 1)


def patch(text, body):
    """Validate and splice body into the public TSX; return the patched source."""
    _validate_body(body)
    _verify_source(text)

    feedback_function = FEEDBACK_HEADER + "\n" + body + ("" if body.endswith("\n") else "\n") + "}\n\n"

    on_click_before = (
        "        onClick={() => {\n"
        "          addItem(product, quantity);\n"
        "          setJustAdded(true);\n"
        "        }}"
    )
    on_click_after = (
        "        onClick={() => {\n"
        "          const current = items.find((item) => item.id === product.id)?.quantity ?? 0;\n"
        "          const message = feedback(current, quantity, MAX_QUANTITY);\n"
        '          if (message !== "") {\n'
        "            setError(message);\n"
        "            setJustAdded(false);\n"
        "            return;\n"
        "          }\n"
        '          setError("");\n'
        "          addItem(product, quantity);\n"
        "          setJustAdded(true);\n"
        "        }}"
    )

    replacements = [
        (
            'import { buttonStyles } from "./styles";',
            'import { buttonStyles } from "./styles";\n'
            'import { MAX_QUANTITY } from "@/context/cart-reducer";',
        ),
        (
            "const { addItem } = useCart();",
            "const { addItem, items } = useCart();",
        ),
        (
            "const [justAdded, setJustAdded] = useState(false);",
            "const [justAdded, setJustAdded] = useState(false);\n"
            '  const [error, setError] = useState("");',
        ),
        (
            COMPONENT_DOC_COMMENT,
            feedback_function + COMPONENT_DOC_COMMENT,
        ),
        (on_click_before, on_click_after),
        (
            "      </span>\n    </>",
            '      </span>\n      {error !== "" ? <p role="alert">{error}</p> : null}\n    </>',
        ),
    ]

    patched = text
    for old, new in replacements:
        patched = _replace_once(patched, old, new)

    if not patched.endswith("\n"):
        patched += "\n"
    return patched
