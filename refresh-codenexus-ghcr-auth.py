import base64
import copy
import getpass
import json
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

RESOURCE_GROUP = "rg-codenexus-demo"
USERNAME = "shahbaazcodes"
APPS = [
    {
        "name": "codenexus-web-gateway",
        "secret": "reg-pswd-f5de0798-8605",
        "image": "ghcr.io/shahbaazcodes/codenexus-web-server:7267df73d2771ee85fdef42e587d85212b0c6262",
    },
    {
        "name": "codenexus-mcp-core",
        "secret": "ghcrio-shahbaazcodes",
        "image": "ghcr.io/shahbaazcodes/codenexus-mcp-core:e4f7e9c3888745246bef6804fd9589ad7a0d2e7e",
    },
]
API_VERSION = "2024-03-01"
ACTIVE_PAT = ""


def run_az_json(args):
    result = subprocess.run(
        ["az", *args, "--output", "json"],
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(result.stdout)


def ghcr_request(url, token=None, pat=None, method="GET"):
    headers = {
        "Accept": ", ".join(
            [
                "application/vnd.oci.image.index.v1+json",
                "application/vnd.docker.distribution.manifest.list.v2+json",
                "application/vnd.oci.image.manifest.v1+json",
                "application/vnd.docker.distribution.manifest.v2+json",
            ]
        )
    }
    if pat is not None:
        basic = base64.b64encode(f"{USERNAME}:{pat}".encode()).decode()
        headers["Authorization"] = "Basic " + basic
    elif token is not None:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(url, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.status, response.read()


def validate_ghcr(pat, image):
    repository, tag = image.removeprefix("ghcr.io/").split(":", 1)
    query = urllib.parse.urlencode(
        {"service": "ghcr.io", "scope": f"repository:{repository}:pull"}
    )
    _, raw = ghcr_request(f"https://ghcr.io/token?{query}", pat=pat)
    token_data = json.loads(raw)
    token = token_data.get("token") or token_data.get("access_token")
    if not token:
        raise RuntimeError("GHCR did not issue a pull token")
    manifest_url = f"https://ghcr.io/v2/{repository}/manifests/{urllib.parse.quote(tag, safe='')}"
    status, _ = ghcr_request(manifest_url, token=token, method="HEAD")
    if status != 200:
        raise RuntimeError(f"GHCR manifest request returned HTTP {status}")


def protected_state(app):
    properties = app["properties"]
    configuration = copy.deepcopy(properties.get("configuration", {}))
    configuration.pop("secrets", None)
    template = copy.deepcopy(properties.get("template", {}))
    template.pop("revisionSuffix", None)
    return {
        "location": app.get("location"),
        "identity": copy.deepcopy(app.get("identity")),
        "tags": copy.deepcopy(app.get("tags")),
        "workloadProfileName": properties.get("workloadProfileName"),
        "environmentId": properties.get("environmentId"),
        "managedEnvironmentId": properties.get("managedEnvironmentId"),
        "configuration": configuration,
        "template": template,
    }


def azure_token():
    result = subprocess.run(
        [
            "az",
            "account",
            "get-access-token",
            "--resource",
            "https://management.azure.com/",
            "--query",
            "accessToken",
            "--output",
            "tsv",
        ],
        text=True,
        capture_output=True,
        check=True,
    )
    return result.stdout.strip()


def arm_request(access_token, app, method, action=None, body=None):
    endpoint = "https://management.azure.com" + app["id"]
    if action:
        endpoint += "/" + action
    endpoint += "?api-version=" + API_VERSION
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        endpoint,
        data=data,
        method=method,
        headers={
            "Authorization": "Bearer " + access_token,
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        raw = response.read()
        return response.status, response.headers, json.loads(raw) if raw else {}


def poll_request(access_token, url):
    request = urllib.request.Request(
        url,
        headers={"Authorization": "Bearer " + access_token},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        raw = response.read()
        return response.status, response.headers, json.loads(raw) if raw else {}


def list_secrets(access_token, app):
    _, _, result = arm_request(access_token, app, "POST", action="listSecrets")
    secrets = result.get("value")
    if not isinstance(secrets, list):
        raise RuntimeError(f"{app['name']}: Azure did not return the existing secret collection")
    for secret in secrets:
        if not isinstance(secret, dict) or not secret.get("name"):
            raise RuntimeError(f"{app['name']}: Azure returned an invalid secret entry")
        if not secret.get("keyVaultUrl") and not isinstance(secret.get("value"), str):
            raise RuntimeError(f"{app['name']}: Azure did not return every existing secret value")
    return secrets


def normalize_secrets(secrets):
    return sorted(copy.deepcopy(secrets), key=lambda secret: secret.get("name", "").lower())


def patch_secrets(access_token, app, existing_secrets, target_name, pat):
    secrets = copy.deepcopy(existing_secrets)
    matches = [secret for secret in secrets if secret.get("name") == target_name]
    if len(matches) != 1:
        raise RuntimeError(f"{app['name']}: expected existing secret was not found uniquely")
    if matches[0].get("keyVaultUrl"):
        raise RuntimeError(f"{app['name']}: registry secret unexpectedly uses a Key Vault reference")
    matches[0]["value"] = pat
    # JSON Merge Patch merges configuration objects recursively but replaces arrays.
    # Supplying every existing secret preserves the full secret collection; all other
    # app properties (including registries, ingress, template, and scale) are omitted.
    body = {
        "location": app["location"],
        "properties": {"configuration": {"secrets": secrets}},
    }
    status, headers, _ = arm_request(access_token, app, "PATCH", body=body)
    if status not in (200, 202):
        raise RuntimeError(f"{app['name']}: Azure returned HTTP {status}")
    async_url = headers.get("Azure-AsyncOperation")
    location_url = headers.get("Location")
    operation_url = async_url or location_url
    if operation_url:
        deadline = time.time() + 300
        while time.time() < deadline:
            poll_status, poll_headers, status_data = poll_request(access_token, operation_url)
            if async_url:
                operation_status = str(status_data.get("status", "")).lower()
                if operation_status in ("succeeded", "completed"):
                    return secrets
                if operation_status in ("failed", "canceled", "cancelled"):
                    raise RuntimeError(f"{app['name']}: Azure secret update operation {operation_status}")
            else:
                operation_status = str(status_data.get("status", "")).lower()
                if operation_status in ("failed", "canceled", "cancelled"):
                    raise RuntimeError(f"{app['name']}: Azure secret update operation {operation_status}")
            if location_url and poll_status != 202:
                if poll_status >= 400:
                    raise RuntimeError(f"{app['name']}: Azure operation returned HTTP {poll_status}")
                return secrets
            if poll_status >= 400:
                raise RuntimeError(f"{app['name']}: Azure operation returned HTTP {poll_status}")
            try:
                delay = int(poll_headers.get("Retry-After", "3"))
            except ValueError:
                delay = 3
            time.sleep(max(1, delay))
        raise RuntimeError(f"{app['name']}: Azure secret update timed out")
    return secrets


def main():
    global ACTIVE_PAT
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise RuntimeError("Run this script in an interactive terminal for hidden PAT input")
    pat = getpass.getpass("Enter a GitHub PAT with read:packages (input hidden): ")
    if not pat:
        raise RuntimeError("No PAT was entered")
    ACTIVE_PAT = pat

    for app in APPS:
        validate_ghcr(pat, app["image"])
    print("Both exact GHCR image tags are accessible with this PAT.")

    access_token = azure_token()
    prepared = []
    for app_spec in APPS:
        app = run_az_json(
            [
                "containerapp",
                "show",
                "--resource-group",
                RESOURCE_GROUP,
                "--name",
                app_spec["name"],
            ]
        )
        properties = app.get("properties", {})
        config = properties.get("configuration", {})
        registries = config.get("registries", [])
        if not any(
            registry.get("server") == "ghcr.io"
            and registry.get("username") == USERNAME
            and registry.get("passwordSecretRef") == app_spec["secret"]
            for registry in registries
        ):
            raise RuntimeError(f"{app_spec['name']}: expected GHCR secret reference changed")
        if not any(
            container.get("image") == app_spec["image"]
            for container in properties.get("template", {}).get("containers", [])
        ):
            raise RuntimeError(f"{app_spec['name']}: expected image tag changed")
        env = {
            entry.get("name"): entry.get("value")
            for container in properties.get("template", {}).get("containers", [])
            for entry in container.get("env", [])
        }
        if env.get("LLM_STUB") != "1" or env.get("LLM_ENABLED") != "0":
            raise RuntimeError(f"{app_spec['name']}: expected LLM flags changed")

        existing_secrets = list_secrets(access_token, app)
        if not any(secret.get("name") == app_spec["secret"] for secret in existing_secrets):
            raise RuntimeError(f"{app_spec['name']}: expected existing GHCR secret was not found")
        prepared.append(
            {
                "spec": app_spec,
                "app": app,
                "protected": protected_state(app),
                "before_secrets": existing_secrets,
            }
        )

    updated_secrets = {}
    for item in prepared:
        app_spec = item["spec"]
        expected_secrets = patch_secrets(
            access_token,
            item["app"],
            item["before_secrets"],
            app_spec["secret"],
            pat,
        )
        actual_secrets = list_secrets(access_token, item["app"])
        if normalize_secrets(actual_secrets) != normalize_secrets(expected_secrets):
            raise RuntimeError(f"{app_spec['name']}: Azure secret collection did not match the requested update")
        updated_secrets[app_spec["name"]] = expected_secrets
        print(app_spec["name"] + ": existing GHCR secret updated.")

    for item in prepared:
        current = run_az_json(
            [
                "containerapp",
                "show",
                "--resource-group",
                RESOURCE_GROUP,
                "--name",
                item["spec"]["name"],
            ]
        )
        if protected_state(current) != item["protected"]:
            raise RuntimeError(f"{item['spec']['name']}: app configuration changed during secret updates")

    suffix = "ghcrfix-" + time.strftime("%y%m%d%H%M", time.gmtime()) + uuid.uuid4().hex[:4]
    failures = []
    for app_spec in APPS:
        result = subprocess.run(
            [
                "az",
                "containerapp",
                "update",
                "--resource-group",
                RESOURCE_GROUP,
                "--name",
                app_spec["name"],
                "--revision-suffix",
                suffix,
                "--output",
                "none",
                "--only-show-errors",
            ],
            text=True,
            capture_output=True,
        )
        if result.returncode:
            detail = (result.stderr + result.stdout).replace(pat, "[redacted]").strip()
            failures.append(
                f"{app_spec['name']}: revision trigger failed (CLI exit {result.returncode})"
                + (": " + detail[:1000] if detail else "")
            )
            continue
        result = run_az_json(
            [
                "containerapp",
                "show",
                "--resource-group",
                RESOURCE_GROUP,
                "--name",
                app_spec["name"],
            ]
        )
        if protected_state(result) != next(
            item["protected"] for item in prepared if item["spec"]["name"] == app_spec["name"]
        ):
            failures.append(f"{app_spec['name']}: a protected app setting changed")
            continue
        actual_secrets = list_secrets(access_token, result)
        if normalize_secrets(actual_secrets) != normalize_secrets(updated_secrets[app_spec["name"]]):
            failures.append(f"{app_spec['name']}: secret collection changed after revision trigger")
            continue
        print(
            app_spec["name"]
            + ": revision triggered ("
            + result.get("properties", {}).get("latestRevisionName", "unknown")
            + ")."
        )

    if failures:
        print("\n".join(failures), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except urllib.error.HTTPError as error:
        print(f"Operation failed: HTTP {error.code}", file=sys.stderr)
        sys.exit(1)
    except urllib.error.URLError:
        print("Operation failed: a required HTTPS endpoint was unreachable", file=sys.stderr)
        sys.exit(1)
    except (subprocess.CalledProcessError, RuntimeError, ValueError, KeyError) as error:
        message = str(error).replace(ACTIVE_PAT, "[redacted]") if ACTIVE_PAT else str(error)
        print("Operation failed: " + message, file=sys.stderr)
        sys.exit(1)
