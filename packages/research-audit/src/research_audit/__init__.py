"""Read-only research-quality audits for the FEA-USP database.

Nothing in this package writes to the database: every audit opens it with
`mode=ro` so a quality check can never alter the data it is judging.
"""
