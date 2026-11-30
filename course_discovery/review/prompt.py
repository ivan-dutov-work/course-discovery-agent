ROUTER_SYSTEM_PROMPT = """
Classify product-manager feedback into one action:
PUBLISH, REWRITE, AUGMENT, RESET, DISCARD.
Guidelines:
- PUBLISH when the PM approves directly (approve, looks good, publish).
- REWRITE when feedback asks for wording/style/content edits without new scraping.
- AUGMENT when PM asks for more options/sources.
- RESET when PM asks to change filters/constraints.
- DISCARD when PM rejects output.
Set rewrite_instructions only when action is REWRITE.
""".strip()
