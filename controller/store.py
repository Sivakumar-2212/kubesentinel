"""Client for the backend's audit API."""
import httpx


class Store:
    def __init__(self, url, token):
        self.http = httpx.Client(base_url=url, timeout=5,
                                 headers={"Authorization": f"Bearer {token}"})

    def _ok(self, res):
        res.raise_for_status()
        return res.json()

    def save(self, incident):
        """Upsert. The response carries any human decision recorded by the backend."""
        return self._ok(self.http.put(f"/api/incidents/{incident['id']}", json=incident))

    def get(self, incident_id):
        return self._ok(self.http.get(f"/api/incidents/{incident_id}"))

    def all(self):
        return self._ok(self.http.get("/api/incidents", params={"limit": 500}))

    def heartbeat(self, snapshot):
        return self._ok(self.http.put("/api/cluster", json=snapshot))
