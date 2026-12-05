"""AWS CloudFront برای مشتری: توزیع با کش خاموش، همه هدرها به مبدأ، WS/XHTTP خودکار؛ مصرف ساعتی از CloudWatch.
مبدأ CloudFront باید دامین باشد → <ip-با-خط-تیره>.sslip.io (همیشه به همان IP اشاره می‌کند)."""
import datetime
import hashlib
import hmac
import re
import secrets
from urllib.parse import quote

import requests

HOST = "cloudfront.amazonaws.com"
API = f"https://{HOST}/2020-05-31"
CACHING_DISABLED = "4135ea2d-6df8-44a3-9df3-4b5a84be39ad"
ALL_VIEWER = "216adef6-5c7f-47e4-b989-5492eafa07d3"


class AwsError(Exception):
    def __init__(self, msg, status=None, code=None):
        super().__init__(msg)
        self.status = status
        self.code = code


def _sign(key, msg):
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def _sigv4(method, host, uri, query, headers, body, ak, sk, service):
    now = datetime.datetime.now(datetime.timezone.utc)
    amz, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    ph = hashlib.sha256(body).hexdigest()
    headers = {**headers, "host": host, "x-amz-date": amz, "x-amz-content-sha256": ph}
    signed = ";".join(sorted(headers))
    canon = "\n".join([method, uri, query, "".join(f"{k}:{str(headers[k]).strip()}\n" for k in sorted(headers)),
                       signed, ph])
    scope = f"{day}/us-east-1/{service}/aws4_request"
    sts = "\n".join(["AWS4-HMAC-SHA256", amz, scope, hashlib.sha256(canon.encode()).hexdigest()])
    k = _sign(_sign(_sign(_sign(("AWS4" + sk).encode(), day), "us-east-1"), service), "aws4_request")
    sig = hmac.new(k, sts.encode(), hashlib.sha256).hexdigest()
    headers["authorization"] = f"AWS4-HMAC-SHA256 Credential={ak}/{scope}, SignedHeaders={signed}, Signature={sig}"
    return {k_: v for k_, v in headers.items() if k_ != "host"}


def _find(xml, tag):
    m = re.search(rf"<{tag}>(.*?)</{tag}>", xml, re.S)
    return m.group(1) if m else None


class CloudFront:
    def __init__(self, ak, sk):
        if not ak or not sk:
            raise AwsError("کلید AWS خالی است")
        self.ak, self.sk = ak, sk

    def _req(self, method, path, body=b"", extra=None):
        p_, _, q_ = path.partition("?")
        q_ = "&".join(sorted(q_.split("&"))) if q_ else ""
        h = dict(extra or {})
        if body:
            h["content-type"] = "application/xml"
        headers = _sigv4(method, HOST, "/2020-05-31" + p_, q_, h, body, self.ak, self.sk, "cloudfront")
        try:
            r = requests.request(method, API + path, data=body or None, headers=headers, timeout=60)
        except requests.RequestException as e:
            raise AwsError(f"شبکه: {e}")
        if r.status_code >= 400:
            code = _find(r.text, "Code") or ""
            msg = _find(r.text, "Message") or r.text[:300]
            raise AwsError(f"AWS {method} {p_} → {r.status_code}: {code} {msg}", r.status_code, code)
        return r

    def check(self):
        r = self._req("GET", "/distribution?MaxItems=100")
        return {"count": int(_find(r.text, "Quantity") or 0)}

    @staticmethod
    def origin_domain(ip):
        return ip.replace(".", "-") + ".sslip.io"

    def create(self, ip, port, comment):
        ref = secrets.token_hex(8)
        xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<DistributionConfig xmlns="http://cloudfront.amazonaws.com/doc/2020-05-31/">
  <CallerReference>{ref}</CallerReference>
  <Origins><Quantity>1</Quantity><Items><Origin>
    <Id>o1</Id><DomainName>{self.origin_domain(ip)}</DomainName><OriginPath></OriginPath>
    <CustomHeaders><Quantity>0</Quantity></CustomHeaders>
    <CustomOriginConfig>
      <HTTPPort>{int(port)}</HTTPPort><HTTPSPort>443</HTTPSPort><OriginProtocolPolicy>http-only</OriginProtocolPolicy>
      <OriginSslProtocols><Quantity>1</Quantity><Items><SslProtocol>TLSv1.2</SslProtocol></Items></OriginSslProtocols>
      <OriginReadTimeout>60</OriginReadTimeout><OriginKeepaliveTimeout>60</OriginKeepaliveTimeout>
    </CustomOriginConfig>
  </Origin></Items></Origins>
  <DefaultCacheBehavior>
    <TargetOriginId>o1</TargetOriginId>
    <ViewerProtocolPolicy>allow-all</ViewerProtocolPolicy>
    <AllowedMethods><Quantity>7</Quantity><Items><Method>GET</Method><Method>HEAD</Method><Method>OPTIONS</Method><Method>PUT</Method><Method>PATCH</Method><Method>POST</Method><Method>DELETE</Method></Items>
      <CachedMethods><Quantity>2</Quantity><Items><Method>GET</Method><Method>HEAD</Method></Items></CachedMethods></AllowedMethods>
    <Compress>false</Compress>
    <CachePolicyId>{CACHING_DISABLED}</CachePolicyId>
    <OriginRequestPolicyId>{ALL_VIEWER}</OriginRequestPolicyId>
  </DefaultCacheBehavior>
  <Comment>{comment[:120]}</Comment>
  <PriceClass>PriceClass_All</PriceClass>
  <Enabled>true</Enabled>
  <ViewerCertificate><CloudFrontDefaultCertificate>true</CloudFrontDefaultCertificate></ViewerCertificate>
  <HttpVersion>http2</HttpVersion>
  <IsIPV6Enabled>true</IsIPV6Enabled>
</DistributionConfig>""".encode()
        r = self._req("POST", "/distribution", xml)
        return {"service_id": _find(r.text, "Id"), "domain": _find(r.text, "DomainName")}

    def _get_cfg(self, did):
        r = self._req("GET", f"/distribution/{did}/config")
        return r.text, r.headers.get("ETag")

    def _put_cfg(self, did, xml, etag):
        return self._req("PUT", f"/distribution/{did}/config", xml.encode(), {"if-match": etag})

    def set_enabled(self, did, on):
        xml, etag = self._get_cfg(did)
        a, b = ("false", "true") if on else ("true", "false")
        new = xml.replace(f"<Enabled>{a}</Enabled>", f"<Enabled>{b}</Enabled>", 1)
        if new != xml:
            self._put_cfg(did, new, etag)

    def suspend(self, did):
        self.set_enabled(did, False)

    def resume(self, did):
        self.set_enabled(did, True)

    def set_origin(self, did, ip, port):
        xml, etag = self._get_cfg(did)
        xml = re.sub(r"<DomainName>[^<]*</DomainName>", f"<DomainName>{self.origin_domain(ip)}</DomainName>", xml, 1)
        xml = re.sub(r"<HTTPPort>\d+</HTTPPort>", f"<HTTPPort>{int(port)}</HTTPPort>", xml, 1)
        self._put_cfg(did, xml, etag)

    def status(self, did):
        r = self._req("GET", f"/distribution/{did}")
        return _find(r.text, "Status"), _find(r.text, "Enabled")

    def delete(self, did):
        """غیرفعال می‌کند؛ حذف نهایی بعد از Deployed شدن توسط کار پس‌زمینه (delete_if_ready)."""
        try:
            self.set_enabled(did, False)
        except AwsError as e:
            if e.status == 404:
                return True
            raise
        return False

    def delete_if_ready(self, did):
        try:
            st, en = self.status(did)
        except AwsError as e:
            if e.status == 404:
                return True
            raise
        if st != "Deployed" or en != "false":
            return False
        r = self._req("GET", f"/distribution/{did}")
        self._req("DELETE", f"/distribution/{did}", extra={"if-match": r.headers.get("ETag")})
        return True

    # ------------------------------------------------------------ CloudWatch
    def _cw(self, params):
        host = "monitoring.us-east-1.amazonaws.com"
        body = "&".join(f"{quote(k, safe='-_.~')}={quote(str(v), safe='-_.~')}"
                        for k, v in sorted(params.items())).encode()
        headers = _sigv4("POST", host, "/", "", {"content-type": "application/x-www-form-urlencoded; charset=utf-8"},
                         body, self.ak, self.sk, "monitoring")
        try:
            r = requests.post(f"https://{host}/", data=body, headers=headers, timeout=60)
        except requests.RequestException as e:
            raise AwsError(f"شبکه: {e}")
        if r.status_code >= 400:
            raise AwsError(f"CloudWatch {r.status_code}: {_find(r.text, 'Message') or r.text[:200]}", r.status_code)
        return r.text

    def _metric(self, did, metric, start, end):
        t = self._cw({"Action": "GetMetricStatistics", "Version": "2010-08-01", "Namespace": "AWS/CloudFront",
                      "MetricName": metric, "Dimensions.member.1.Name": "DistributionId",
                      "Dimensions.member.1.Value": did, "Dimensions.member.2.Name": "Region",
                      "Dimensions.member.2.Value": "Global",
                      "StartTime": datetime.datetime.fromtimestamp(start, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                      "EndTime": datetime.datetime.fromtimestamp(end, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                      "Period": 3600, "Statistics.member.1": "Sum"})
        out = {}
        for blk in re.findall(r"<member>(.*?)</member>", t, re.S):
            ts, sm = _find(blk, "Timestamp"), _find(blk, "Sum")
            if not ts or sm is None:
                continue
            h = int(datetime.datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S")
                    .replace(tzinfo=datetime.timezone.utc).timestamp()) // 3600 * 3600
            out[h] = out.get(h, 0) + int(float(sm))
        return out

    def usage_hours(self, did, start, end):
        start = int(start) // 3600 * 3600
        up = self._metric(did, "BytesUploaded", start, end)
        down = self._metric(did, "BytesDownloaded", start, end)
        return {h: (up.get(h, 0), down.get(h, 0)) for h in set(up) | set(down)}
