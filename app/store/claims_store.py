"""In-memory claims store, keyed by claim_id.

A class (rather than bare module-level state) so tests can instantiate an
isolated store instead of sharing global state across test cases.
"""

from typing import Dict, Optional

from app.models.schemas import ClaimResponse


class InMemoryClaimsStore:
    def __init__(self) -> None:
        self._claims: Dict[str, ClaimResponse] = {}

    def save(self, claim: ClaimResponse) -> None:
        self._claims[claim.claim_id] = claim

    def get(self, claim_id: str) -> Optional[ClaimResponse]:
        return self._claims.get(claim_id)


claims_store = InMemoryClaimsStore()
