"""Current-session HTTP inside the pinned candidate; never a new auth identity."""
from __future__ import annotations

import copy
import ipaddress
import json
import re
from urllib.parse import urlsplit

from contract_transition_identity import ContractTransitionIdentity

# The destination is fixed inside the already running candidate container. No
# proxy, redirect, arbitrary URL, credential file or environment secret is used.
HTTP_ONCE = r'''
import http.client,json,sys
try:
    p=json.loads(sys.stdin.buffer.read(32769))
    c=http.client.HTTPConnection("127.0.0.1",8080,timeout=p["timeout"])
    c.request(p["method"],p["path"],body=json.dumps(p["body"]).encode() if p["body"] is not None else None,
        headers=p["headers"])
    r=c.getresponse()
    raw=r.read(1048577)
    if len(raw)>1048576 or r.status!=200:
        print(json.dumps({"status":r.status,"body":None}))
    else:
        body=json.loads(raw)
        keys=("user_id","role","org_id","project_ids","display_name","force_password_change") if p["path"]=="/auth/me" else (
            "status","audit_id","operation_id","diagnostics_id","contract_rebuild","queued_jobs",
            "import_type","entity_type","rebuild_id","run_id","job_id","already_completed")
        print(json.dumps({"status":r.status,"body":{k:body[k] for k in keys if k in body}}))
    c.close()
except BaseException:
    print('{"status":0,"body":null}')
    sys.exit(1)
'''


def _require(ok):
    if not ok:
        raise ValueError("Contract transition transport binding rejected")


class CandidateAPI:
    def __init__(self, io, owner, identity):
        _require(type(identity) is ContractTransitionIdentity)
        self.io, self.owner, self.identity = io, owner, identity
        self.container_id = None
        self.confirm_attempted = False
        self.attempted_jobs = set()

    def _target(self):
        io, owner = self.io, self.owner
        io.guard(owner)
        io.contract_admission.guard(io, owner)
        proof = io.contract_admission.qualification["authentication_transport"]
        api = io.inspect(io.cfg["managed_names"][0])
        _require(api["State"]["Running"] and api["Image"] == io.plan["candidate_image"])
        _require(re.fullmatch(r"[0-9a-f]{64}", api["Id"]))
        if self.container_id is None:
            self.container_id = api["Id"]
        _require(api["Id"] == self.container_id)
        _require(all(not io.inspect(n)["State"]["Running"] for n in (
            io.cfg["managed_names"][1], io.cfg["gateway_name"])))
        # The API's HTTP client can honor process proxy variables. An exact
        # auth IP does not pin the destination if a proxy can receive the bearer.
        _require(not any(v.partition("=")[0].upper() in {
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"} and v.partition("=")[2]
            for v in api["Config"].get("Env", [])))
        values = [v.split("=", 1)[1] for v in api["Config"].get("Env", [])
                  if v.startswith("BUSINESS_API_GOTRUE_INTERNAL_URL=")]
        _require(values == [proof["origin"]] and bool(proof["origin"]))
        from contract_publication_queries import api_publication_mode, verify_reader_mode

        mode = api_publication_mode(api["Config"])
        _require(mode == getattr(io, "contract_publication_mode", None))
        verify_reader_mode(mode)
        amounts = [v.split("=", 1)[1] for v in api["Config"].get("Env", [])
                   if v.startswith("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED=")]
        _require(len(amounts) <= 1)
        enabled = (amounts[0] if amounts else "0") == "1"
        reviewed = io.contract_admission.qualification["transition_readback"]["manual_source_amounts_enabled"]
        _require(type(reviewed) is bool and enabled == reviewed)
        io.contract_manual_source_amounts_enabled = enabled
        auth = io.inspect(proof["container"])
        _require(auth["Id"] == proof["container_id"] and auth["Image"] == proof["image"]
                 and auth["State"]["Running"])
        _require(auth["NetworkSettings"]["Networks"] == proof["networks"])
        origin = urlsplit(proof["origin"])
        _require(origin.scheme in {"http", "https"}
                 and origin.username is None and origin.password is None
                 and origin.path in {"", "/"} and not origin.query and not origin.fragment
                 and origin.port == proof["port"])
        # Only a literal address on the exact shared Docker network is qualified.
        # An alias on another auth network (or DNS/hosts override) is not proof
        # of where the candidate will send the current session bearer.
        try:
            address = ipaddress.ip_address(origin.hostname)
        except ValueError:
            address = None
        _require(address is not None and not address.is_loopback
                 and not address.is_unspecified and not address.is_multicast
                 and "%" not in origin.hostname)
        host = api.get("HostConfig")
        _require(type(host) is dict)
        _require(all(host.get(key) in (None, []) for key in (
            "ExtraHosts", "Dns", "DnsOptions", "DnsSearch")))
        _require(host.get("NetworkMode") not in {"host", "none"}
                 and not str(host.get("NetworkMode", "")).startswith("container:"))
        api_networks = {v.get("NetworkID") for v in api["NetworkSettings"]["Networks"].values()
                        if isinstance(v.get("NetworkID"), str) and v["NetworkID"]}
        address_key = "IPAddress" if address.version == 4 else "GlobalIPv6Address"
        matches = [network for network in proof["networks"].values()
                   if network.get("NetworkID") in api_networks
                   and network.get(address_key) == origin.hostname]
        _require(len(matches) == 1)
        return api["Id"]

    def _request(self, method, path, body=None):
        cid = self._target()
        remaining = int((self.io.deadline - self.io.clock()).total_seconds()) - 2
        _require(remaining > 0)
        timeout = min(60, remaining)
        who = self.identity
        packet = dict(method=method, path=path, body=body, timeout=timeout,
            headers={"Authorization": "Bearer " + who.bearer,
                     "X-CostFlow-Actor-Session-Id": who.actor_session_id,
                     "X-CostFlow-Client-Version": "2.4.27",
                     "Content-Type": "application/json"})
        data = json.dumps(packet).encode()
        _require(len(data) <= 32768)
        try:
            raw = self.io.run([self.io.cfg.get("docker_executable", "docker"), "exec", "-i",
                cid, "python", "-c", HTTP_ONCE], input=data, timeout=timeout + 1)
            result = json.loads(raw)
            _require(result["status"] == 200 and type(result["body"]) is dict)
            self._target()
            return result["body"]
        except BaseException:
            # A mutating request may have committed. Do not repeat it or expose
            # an upstream exception/body; the original receipt owns recovery.
            raise RuntimeError("Contract API outcome requires original-receipt readback") from None

    def authenticate(self):
        user = self._request("GET", "/auth/me")
        _require(user.get("user_id") == self.identity.user_id
                 and user.get("org_id") == self.identity.org_id
                 and user.get("role") in {"admin", "super_admin"}
                 and user.get("force_password_change") is False)
        projects = user.get("project_ids")
        display = user.get("display_name")
        _require(type(projects) is list and len(projects) <= 1024
                 and all(type(p) is str and 0 < len(p) <= 256
                         and not any(ord(c) < 32 or ord(c) == 127 for c in p) for p in projects)
                 and len(set(projects)) == len(projects)
                 and type(display) is str and len(display) <= 1024
                 and not any(ord(c) < 32 or ord(c) == 127 for c in display))
        current = {key: copy.deepcopy(user[key]) for key in (
            "user_id", "org_id", "role", "project_ids", "display_name", "force_password_change")}
        _require(not hasattr(self, "auth_me_user") or self.auth_me_user == current)
        self.auth_me_user = current
        # Preserve the original implicit None return; never fabricate a role.


    def confirm(self):
        _require(not self.confirm_attempted)
        self.confirm_attempted = True
        return self._request("POST", f"/imports/files/{self.identity.run_id}/confirm",
            {"preview_token": self.identity.preview_token, "base_revision": self.identity.base_revision})

    def run_job(self, job_id):
        _require(type(job_id) is str and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", job_id)
                 and job_id not in self.attempted_jobs)
        self.attempted_jobs.add(job_id)
        return self._request("POST", f"/imports/contracts/rebuilds/{self.identity.rebuild_id}/jobs/run-once",
            {"run_id": self.identity.run_id, "job_id": job_id})
