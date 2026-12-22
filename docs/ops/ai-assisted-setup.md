# AI-assisted setup

We're working to make MEDRE configuration easier. Start with the
[guided configuration](guided-configuration.md) commands to build and preview
a route. If you use an agent, it can help you build a configuration from any
starting point — an empty directory, a list of services, or a file that fails
checks — or reason through a change involving several conversations.

Give the agent the MEDRE version you run, the corresponding guide, and just
enough detail to describe the route. Use consistent stand-ins for private
room IDs, hostnames, and adapter names. Keep credentials, identity files, and
databases local. Run checks against your real configuration on your own machine
and share only the relevant sanitized output.

## Build a configuration from nothing

```text
I installed MEDRE <version> and have no configuration files yet. I have
a Matrix account and a Meshtastic radio I can reach over serial, and I
want one Matrix room bridged both ways with radio channel 0.

Interview me one question at a time until you can write my
configuration. Use MEDRE's guided configuration and transport setup
guides for my version. Give me the exact `medre config native` command
for each connection, explain what each wizard prompt means and which
answers stay private, and finish with a first route the wizard saves
as a draft, plus the output I should review from `medre config check`,
`medre routes plan`, and `medre config preview-message` on that saved
draft before I adopt anything into my real setup. Use
placeholders for anything I haven't supplied, and leave the commands
and the saving to me.
```

## Write a configuration from my services

```text
Here is everything I want connected, in plain terms: a Matrix account on
<homeserver stand-in> with room <room stand-in>, a Telegram bot whose
token stays on my machine, and a Meshtastic node on channel 2, with radio
traffic flowing into the Matrix room but nothing sent back to the radio.

Turn this into a working configuration using MEDRE's configuration
reference for <version>: the connection instances with private fields
marked, then the route with explicit directionality. Use stand-ins for
every private value. Show me the draft files and the output I should
expect from `medre config check` and `medre routes plan` before I adapt
anything to my real setup.
```

## Repair a failing configuration

```text
`medre config check` exits 2 on my machine. Here is the sanitized error
output, with stand-ins for every private value: <paste the output>.

Point at the key that is wrong in my file's own vocabulary, explain what
the checker expected instead, and propose the smallest edit that makes
the file pass. Do not ask me to paste credentials or the whole file. I
run the checks locally and share only the relevant output.
```

## Extend a working bridge

```text
My bridge works and passes `medre config check`. I want to add a second
leg: a new Meshtastic channel 3 flowing one way into the same Matrix
room, without touching the existing route.

Use MEDRE's guided configuration flow for <version>: `--config` on my
current file, `--output` to a draft next to it, and `--map-one-way`
naming the one-way leg, with the direction made explicit in the
`medre routes plan` output. Preserve the existing routes, and show me
the before and after plans so I can see exactly what the new leg
changes before I decide.
```

## Set up a first route

```text
My Matrix and Meshtastic connections are already in connections.yaml. Help
me forward text from one Matrix test room to Meshtastic channel 0, one way.
Use MEDRE's guided configuration and transport setup guides for my version.

Show me where to put the connection names, Matrix room ID, and radio
channel number. Use placeholders for anything I haven't supplied. Give me
a config bridge command with the direction explicit, a preview I can
review before saving, and the checks to run against the new file. Tell me
which direction I should see in the plan. Leave connecting to the services
and sending a test message to me.
```

## Review a change to an existing bridge

```text
I want two Matrix announcement rooms to feed the same radio channel, with
no radio traffic forwarded back. I'll share the sanitized route definitions
and current output of medre routes plan --json.

List which room should send to which channel. Check whether an existing
route already forwards either room's messages or sends radio traffic back.
Use MEDRE's configuration reference to propose the smallest change in a
separate draft file. Preserve unrelated routes and policies. Show which
connections and directions should change in the before and after plans.
```

## Investigate a missing message

```text
I expected a message from radio channel 2 to match my bridge route, but it
didn't appear in the destination room. Give me a medre routes explain
command that uses the radio connection name, channel number, and event
kind. If the route checks a sender allowlist, include the sender input
too. Use placeholders for private values.

I'll share the sanitized report. Point to the rule or field that determined
the match. If a route matches and policy allows it, tell me what evidence
I'd need to check delivery. Keep this investigation read-only.
```

Review the output of `medre config check` and `medre routes plan` before
starting a bridge. The [route explanation guide](guided-configuration.md#explain-a-route-decision)
covers what you can verify offline. Use [troubleshooting](troubleshooting.md)
when the question involves a live connection or delivery.
