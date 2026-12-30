# Security Policy

To report a security vulnerability, please email security@pypsa.org.

Local mode answers API requests only with the token of the current start. The token does not protect
against processes of the same account, against root, against a server that another account runs on
another `localhost` port and the user visits, or against anyone who reads the unencrypted traffic of
a `--unsafe-network` bind. See [local mode](docs/threat-model.md#local-mode) in the threat model.

For how the assistant's sandbox, credentials and private routes are bounded, see
[docs/threat-model.md](docs/threat-model.md).
