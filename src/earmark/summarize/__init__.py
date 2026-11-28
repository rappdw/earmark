"""Summaries on a local model server (step 37).

``base`` and ``options`` are light (the runner, the factory and the API import them). The
clients live in ``http``, ``openai_compat`` and ``ollama``, and ``build`` builds them; nothing
imports those until a real backend is chosen.
"""
