Put host-specific settings in `<hostname>.json`. The fleet defaults are in
`../fleet.json`. Host settings override individual service and sysctl keys
and replace port lists. An empty object makes no changes.

For example, if the host must run a printing service, propose the following.

```json
{
  "services": { "printing": true }
}
```

Supported fields are `services` (service names to booleans), `sysctl` (names
to integers), `tcpPorts` and `udpPorts` (arrays of port numbers). Every
change requires review. Leave OS scripts, instructions and the fleet's Nix
modules to operators.
