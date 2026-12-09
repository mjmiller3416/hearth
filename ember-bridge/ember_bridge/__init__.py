"""Ember's bridge: the half of Hearth's voice assistant that runs on the home server.

It long-polls the hub (Hearth) for a turn, turns speech into text, asks Claude with a closed
set of tools, turns the answer into speech and posts the pieces back. The contract with the
hub is docs/ember.md in the Hearth repo.
"""

__version__ = "0.1.0"
