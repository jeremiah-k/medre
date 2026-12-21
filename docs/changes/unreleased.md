# Unreleased changes

Release summaries come from merged PR descriptions and GitHub's generated
release notes. Add a short entry here only when operator actions or a coherent
multi-PR explanation would otherwise be hard to find. See the
[change process](../dev/change-process.md).

## Attachments across five chat adapters

Telegram, Discord, Chatmail, XMPP, and SimpleX Chat declare native attachment
support and relay media through the generic durable attachment relay, joining
Matrix. Bytes move only while `attachments.enabled` is `true`; the defaults
cap one file at 10 MiB, total retention at 256 MiB, concurrent transfers at
two, and one transfer at 60 seconds. With the feature disabled, media events
carry honest unavailable descriptors instead of bytes. Platform boundaries
stay honest per transport: Telegram fetches through the Bot API's 20 MB
`getFile` ceiling, Discord uploads one multipart file named by the
descriptor, Chatmail reads native blobs its core has already downloaded,
XMPP fetches one bounded HTTP(S) reference and uploads through XEP-0363, and
SimpleX Chat admits a file invitation's verified bytes only after the
transfer completes. See each transport profile for the per-platform
descriptors and ceilings.
