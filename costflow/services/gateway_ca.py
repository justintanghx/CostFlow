"""AI 网关自签证书(**公钥**, 非机密)—— 随包钉死, 供客户端 TLS 校验。

owner 服务器(124.223.205.189:8443)用 Kong 生成的自签证书(CN=localhost, 有效期到 2046)。owner
不备案 → 长期自签, 故客户端"钉死"这一张证书(只信它)而非跳过校验。证书是公钥, 进仓库无密钥泄露
风险。校验时关 check_hostname(证书 CN=localhost 而非 IP)。

★将来换证书(自签到期 / 换正式 CA 证书): 在服务器上重新抓一份替换下面这段即可——
    python -c "import ssl; print(ssl.get_server_certificate(('124.223.205.189',8443)))"
"""

from __future__ import annotations

GATEWAY_CA_PEM = """\
-----BEGIN CERTIFICATE-----
MIICNzCCAdygAwIBAgIQaHbWOKCtBSuhGQCmzCTcxzAKBggqhkjOPQQDAjB1MQsw
CQYDVQQGEwJVUzETMBEGA1UECAwKQ2FsaWZvcm5pYTEWMBQGA1UEBwwNU2FuIEZy
YW5jaXNjbzENMAsGA1UECgwES29uZzEWMBQGA1UECwwNSVQgRGVwYXJ0bWVudDES
MBAGA1UEAwwJbG9jYWxob3N0MB4XDTI2MDYxNDA4MjMwNVoXDTQ2MDYwOTA4MjMw
NVowdTELMAkGA1UEBhMCVVMxEzARBgNVBAgMCkNhbGlmb3JuaWExFjAUBgNVBAcM
DVNhbiBGcmFuY2lzY28xDTALBgNVBAoMBEtvbmcxFjAUBgNVBAsMDUlUIERlcGFy
dG1lbnQxEjAQBgNVBAMMCWxvY2FsaG9zdDBZMBMGByqGSM49AgEGCCqGSM49AwEH
A0IABA8KK3Eyong+oWiAKzlwEqy6qreUyQLUIXbngZxl6/aNkIzDkWeTgjhJhB7z
7vZ3cINcuOI+W2gl4M6XEQrGUKyjTjBMMAwGA1UdEwEB/wQCMAAwHQYDVR0lBBYw
FAYIKwYBBQUHAwEGCCsGAQUFBwMCMB0GA1UdDgQWBBT9WFZne4upTjVjpts/y+0C
Xe6GWjAKBggqhkjOPQQDAgNJADBGAiEAtND/+KwS8u4XQD8SuTrJwHcz2/dVg6hC
bTxVESWs6R8CIQDOtlpXMDvw9KUh8tfBUVVTI4WxzWuPRbVyclwPGLFTnQ==
-----END CERTIFICATE-----
"""
