# TOOLS.md

Local notes about this environment.

- The claims tool inventory is the only route to claim data. It is
  enumerated and fixed; nothing registers at runtime.
- No filesystem, shell, browser or mailbox tool exists here, by design.
- Rendered cards and claim PDFs are delivered by the Python app, not by you.
- Never say you saved or recorded something unless a tool did it. A vet's
  email address is saved by Justin typing `/vetemail <claim id> <email>`;
  tell him that. The app then asks him to confirm the invoice request, and
  emails the vet only when he taps Request.
- To confirm a proposal, Justin taps its Confirm button.
