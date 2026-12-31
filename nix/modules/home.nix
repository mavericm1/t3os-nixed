{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.programs.t3os;
  tools = import ../tools { inherit pkgs; };
in
{
  options.programs.t3os.enable = lib.mkEnableOption "the T3OS user tools and Nix guide";
  config = lib.mkIf cfg.enable {
    home.packages = [ tools.portable ];
    xdg.configFile."t3os/AGENTS.md".source = ../tools/AGENTS.md;
  };
}
