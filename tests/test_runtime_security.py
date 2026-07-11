from business_api.runtime_security import load_compose, verify_runtime


def _runtime(**updates):
    value={"tls_only":True,"approved_sans":["api.example"],"certificate_sans":["api.example"],"expected_pin":"pin","observed_pin":"pin","min_swap_mb":1024,"host_swap_mb":1024}
    value.update(updates)
    return value


def _good_service():
    return {"ports":["443:443/tcp"],"deploy":{"resources":{"limits":{"memory":"1G","cpus":"1.0","pids":256}}},"restart":"unless-stopped","healthcheck":{"test":["CMD","true"],"timeout":"5s","retries":3,"start_period":"10s"}}


def test_good_compose_and_checked_override_are_hardened():
    override=load_compose("business_api/runtime-security.override.yml")
    service=override["services"]["business_api"]
    service["ports"]=["443:443/tcp"]
    assert not verify_runtime({"services":{"business_api":service}}, _runtime())


def test_bad_fixtures_report_every_control_and_safe_paths_only():
    bad={"services":{"api":{"ports":["0.0.0.0:8000:8000/tcp",{"target":5432,"published":5432}],"environment":{"DB_PASSWORD":"redacted-value"},"labels":{"url":"postgresql://hidden"},"command":"TOKEN=hidden","deploy":{"resources":{"limits":{"memory":"0","cpus":"0","pids":0}}},"restart":"no","healthcheck":{"test":[]}}}}
    findings=verify_runtime(bad,_runtime(tls_only=False,approved_sans=[],certificate_sans=[],expected_pin="",observed_pin="",host_swap_mb=None))
    codes={item.code for item in findings}
    assert {"public_8000","public_postgres","tls_required","certificate_san","certificate_pin","limit_memory","limit_cpus","limit_pids","restart_policy","healthcheck","host_swap_missing","compose_secret"} <= codes
    assert all("hidden" not in item.path and "redacted-value" not in item.path for item in findings)
