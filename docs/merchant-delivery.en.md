# Final approval, delivery and repeat orders

[中文](merchant-delivery.md) · English · [Русский](merchant-delivery.ru.md)

Use the workspace settings in [Mobile review](client-review.en.md) and database revision 039. Every asset must allow the named approver to review it. Keep internal-only footage local.

1. In the canvas, resolve comments or request clarification. You can group duplicates in one round by copying the resolved item's result and revised timestamp. Both originals remain. Agree on extra rounds first.
2. For price changes, update the order and confirm the new brief. Web jobs with a source film and price card can rebuild a local text card at the existing 400 ms dissolve. You may also replace entire shots with muted footage from the brief at matching boundaries. Original program audio stays. Check old overlays, voice, prices, brand layers and covers manually.
3. Confirming revisions leaves final approval pending. In mobile review, choose the version and open final approval. Select a cover frame and fit. Inspect both covers, product, terms, platform, copy, topics, AI disclosure and checklist.
4. Issuing the link closes the previous round and its downloads. Verify the named person and share the approval code through a separate channel. Reviewers can submit comments or approve this exact package with the code. Record offline approval only with evidence of explicit consent to this package. Changes require fresh approval.
5. Authorize pickup separately and give the recipient a separate download code. Refresh the review page. Download individual files or a ZIP containing the film, portrait and landscape covers, post text and a SHA-256 manifest. Record delivery after verifying receipt. Stop downloads or withdraw approval with a reason. Saved and buffered files cannot be recalled.

Record actual publication and platform check results manually. No posts or payments are sent. Enter cumulative amounts per order and leave unknown amounts blank. The latest statement supersedes earlier amounts. Contribution deducts verified external costs and active labor from net receipts. Waiting time is separate. Repeat orders keep the source version, style and eligible media references. Reconfirm the product, price, schedule and permissions. Combined contribution appears once both statements are verified.

Run `python -m scripts.retire_delivery WORKSPACE ORDER ACTOR` to list expired private copies. Check retention and backups before explicitly adding `--apply` to remove them. Originals and backups have separate retention schedules.
