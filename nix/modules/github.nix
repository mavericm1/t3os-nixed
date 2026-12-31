{
  config,
  lib,
  pkgs,
  ...
}:
let
  management = pkgs.writeShellApplication {
    name = "t3os-github";
    runtimeInputs = with pkgs; [
      age
      sops
      systemd
      dialog
    ];
    text = ''
      exec ${pkgs.python3}/bin/python3 -Es ${../../installer}/github_access.py "$@"
    '';
  };
  agentGh = pkgs.writeShellApplication {
    name = "gh";
    text = ''
      if [[ -r /run/t3os-github/agent && -z "''${GH_TOKEN:-}" && -z "''${GITHUB_TOKEN:-}" ]]; then
        GH_TOKEN=$(< /run/t3os-github/agent)
        export GH_TOKEN
      fi
      exec ${lib.getExe pkgs.gh} "$@"
    '';
  };
in
{
  environment.systemPackages = [ management ];
  environment.etc."t3os/admin-user" = lib.mkIf (config.t3os.adminUser != null) {
    text = config.t3os.adminUser + "\n";
  };
  users.users.${config.t3os.user}.packages = [ (lib.hiPrio agentGh) ];
  programs.git = {
    enable = true;
    config.credential."https://github.com".helper = "!gh auth git-credential";
  };

  # Optional on-disk SOPS payload. The two runtime files belong to different
  # logins. Only gh and authenticated fleet operations receive a token.
  systemd.services.t3os-github = {
    description = "Load local T3OS GitHub credentials";
    wantedBy = [ "multi-user.target" ];
    before = [
      "sshd.service"
      "systemd-user-sessions.service"
    ];
    unitConfig.ConditionPathExists = "/var/lib/t3os/github.sops.json";
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      ExecStart = "${lib.getExe management} materialize";
      RuntimeDirectory = "t3os-github";
      RuntimeDirectoryMode = "0755";
      UMask = "0077";
      NoNewPrivileges = true;
      ProtectHome = true;
      ProtectSystem = "strict";
      PrivateTmp = true;
      PrivateNetwork = true;
    };
  };
}
