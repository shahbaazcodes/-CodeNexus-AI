import secrets
import base64
import hashlib
import urllib.parse

# 1. Generate fresh cryptographically random code_verifier (RFC 7636: 43-128 chars, base64url-safe)
code_verifier = secrets.token_urlsafe(96)

# 2. Compute PKCE code_challenge = base64url(sha256(code_verifier)), no padding
sha256_digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
code_challenge = base64.urlsafe_b64encode(sha256_digest).rstrip(b"=").decode("ascii")

# 3. Generate fresh cryptographically random OAuth state
state = secrets.token_urlsafe(32)

# 4. Authorization server metadata from existing Cline config
auth_endpoint = "https://us-east-1.oauth.signin.aws/v1/authorize"
client_id = "arn:aws:signin:us-east-1::external-client/dcr/c8b86150-2c3e-459e-ab3d-9937aa105967"
redirect_uri = "http://127.0.0.1:1456/mcp/oauth/callback"

# 5. Build authorization URL (code_challenge and state in URL; code_verifier kept secret)
params = {
    "response_type": "code",
    "client_id": client_id,
    "redirect_uri": redirect_uri,
    "scope": "aws-mcp",
    "code_challenge": code_challenge,
    "code_challenge_method": "S256",
    "state": state,
}
auth_url = auth_endpoint + "?" + urllib.parse.urlencode(params)

# Output only public values — code_verifier is NOT printed
print("AUTHORIZATION_URL=" + auth_url)
print("STATE=" + state)
print("CODE_CHALLENGE=" + code_challenge)
print("CODE_VERIFIER_STORED_SECURELY=yes")