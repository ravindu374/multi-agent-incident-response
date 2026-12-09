"""MCP servers of the on-call team (Block 9).

  evidence  the "look" server: read-only evidence tools for one domain (started once per domain)
  gateway   the execution gateway: the only way a fix runs (Block 9b); its parts:
              tickets  signed execution tickets (stdlib only, so the service can sign without the SDK)
              guards   the checks, in order, as plain functions
              ledger   what ran (never twice) and the append-only, hash-chained audit log
  backends  where the answers come from (recorded evidence) and what carries out a change (dry run,
            the lab's simulation; the live sandbox later)

Only the team's own agents connect to the evidence servers, and only the service's executor to the gateway:
over a private pipe (stdio) when the service starts them as child processes, never through a port another
program could reach.
"""
