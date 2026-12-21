import logging

import httpx

logger = logging.getLogger(__name__)


class XuiV3Error(RuntimeError):
    pass


class XuiV3Client:
    """Minimal async client for the 3X-UI v3 panel REST API (Bearer token auth).

    The v3 panel routes client operations through /panel/api/clients/* and no
    longer exposes the legacy /panel/api/inbounds/addClient endpoints that
    py3xui relies on.
    """

    def __init__(self, host: str, token: str, timeout: float = 30.0) -> None:
        self._base = host.rstrip("/") + "/panel/api"
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        }
        self._client = httpx.AsyncClient(verify=False, timeout=timeout)

    async def close(self) -> None:
        await self._client.aclose()

    async def _request(self, method: str, path: str, **kwargs):
        response = await self._client.request(
            method, f"{self._base}{path}", headers=self._headers, **kwargs
        )
        try:
            body = response.json()
        except Exception:
            body = {}
        if response.status_code >= 400 or not body.get("success", False):
            raise XuiV3Error(
                f"{method} {path}: HTTP {response.status_code} {body.get('msg', response.text[:200])}"
            )
        return body.get("obj")

    async def list_inbounds(self) -> list[dict]:
        obj = await self._request("GET", "/inbounds/list")
        return obj or []

    async def list_clients(self) -> list[dict]:
        obj = await self._request("GET", "/clients/list")
        if isinstance(obj, dict):
            return obj.get("clients") or []
        return obj or []

    async def add_client(self, inbound_ids: list[int], client: dict):
        return await self._request(
            "POST", "/clients/add", json={"client": client, "inboundIds": inbound_ids}
        )

    async def update_client(self, email: str, client: dict):
        return await self._request("POST", f"/clients/update/{email}", json=client)

    async def delete_client(self, email: str):
        return await self._request("POST", f"/clients/del/{email}")
