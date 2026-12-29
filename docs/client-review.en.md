# Mobile video review · 7d.1

[中文](client-review.md) · English · [Русский](client-review.ru.md)

The page uses your saved language or your browser language. Choose Chinese, English or Russian at the top. The page reloads and restores comments saved in the same tab. The video, store and product names, instructions and comments stay in their original language.

## For reviewers

1. Open the invitation on your phone and tap **Open video**. You do not need an account. Keep the link private.
2. Tap **Comment here** to pause. Adjust the start time in seconds. Leave the end blank for one moment or enter an end time for a range. A range includes the start and excludes the end, with millisecond precision. Choose **Full video** for general feedback.
3. Pick a category, describe the change and tap **Add comment**. Tap a timestamp to replay the scene. You can edit or delete comments before sending. Keep the tab open if the browser cannot save your draft.
4. Tap **Send feedback** once for the entire list, up to 100 comments of 1,000 characters each. If the receipt is missing, tap **Check and retry** to resend the same request. This cannot duplicate your submission. Feedback leaves the video, billing and final approval unchanged.

## For producers

Open the order in **Merchant workspace → Production orders**. Under **Commercial canvas → Mobile review**, choose a saved version and tap **Preview video**. Check the store, product and version. Both MP4-only drafts and drafts with a shot timeline are supported.

1. Choose a reviewer authorized for every asset in this version. Internal production permission alone does not allow invitations.
2. Add an optional message and set the lifetime (72 hours by default). Access ends at the earliest of the requested expiry, asset permission expiry and campaign deadline in the registered time zone.
3. Create the link and copy it immediately. It appears only once. Share it manually with the designated person. Each order has one active link tied to a fixed video and timeline. Saving a new draft leaves that link unchanged. Revoke a lost link before creating another.
4. Tap **Refresh feedback** and choose a version to see its history. Tap a timestamp to jump to the video. Where available, the list identifies shots, price cards and branded endings. A time alone does not imply a shot number.
5. If necessary, enter the client’s exact words and a source record ID on their behalf. The system records the operator and source. The first submission completes the round. For corrections, revoke the link and start a new round. Earlier records remain available.

## Deployment and shutdown

- Back up the database and migrate from 038 to 039. A round stores the invitation and feedback together with the version, media and timeline digests, store, product, message and reviewer. Sessions are stored separately. Existing rounds prevent a direct downgrade.
- Set `CLIENT_REVIEW_WORKSPACES` to comma-separated workspace IDs with the merchant workspace and commercial canvas enabled. Review is off by default. Demo builds omit the client page.
- Serve `review.html`, its static assets and `/api/v1/review/` on one trusted HTTPS origin. Forward Host, protocol and Range. A dedicated review host can serve just these resources. Replace the workbench origin in the generated link before sharing. Keep the workbench, media directories and database private.
- Opening the video exchanges the invitation in the URL fragment for a path-scoped HttpOnly session lasting up to two hours. Only credential digests are stored. Keep links, invitation headers and cookies out of logs. Anyone with the link can watch and comment. The link cannot establish identity or authorize final delivery. Revocation cannot recall buffered media.
- Revoke a link in the order, or remove the workspace from the list and restart the service. Access, media requests and submissions recheck permissions. Staff can still read history at `GET /api/v1/web/commercial/orders/{order_id}/reviews` and revoke via `POST …/reviews/{id}/revoke`. Orders, versions and receipts are retained.
