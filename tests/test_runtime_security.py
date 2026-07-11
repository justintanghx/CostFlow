from business_api.runtime_security import repair_checklist, verify_runtime


def test_runtime_security_accepts_hardened_topology():
    config={"published_ports":["443:443"],"tls_only":True,"approved_sans":["api.example"],"certificate_sans":["api.example"],"certificate_pin":"p","expected_pin":"p","limits":{"memory":"1G","cpus":"1","pids":256,"restart":"always","healthcheck":"ok"},"host_swap_mb":1024,"min_swap_mb":1024,"compose_contains_secret":False}
    assert not verify_runtime(config)


def test_runtime_security_reports_each_unsafe_surface():
    fixes=repair_checklist({"published_ports":["8000","5432"],"tls_only":False,"approved_sans":["api"],"certificate_sans":[],"certificate_pin":"old","expected_pin":"new","limits":{},"host_swap_mb":0,"compose_contains_secret":True})
    assert len(fixes)>=11
    assert any("PostgreSQL" in fix for fix in fixes)
