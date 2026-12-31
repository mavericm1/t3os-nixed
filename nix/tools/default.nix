{ pkgs }:
let
  inherit (pkgs) lib;
  installT3 = pkgs.writeShellApplication {
    name = "t3os-install-t3";
    runtimeInputs = with pkgs; [
      coreutils
      curl
      gnutar
      gzip
      gnugrep
      gnused
      gawk
      jq
    ];
    text = builtins.readFile ./install-t3.sh;
  };
  shareScreen = pkgs.writeShellApplication {
    name = "t3os-share-screen";
    runtimeInputs = with pkgs; [
      coreutils
      openbox
      tigervnc
    ];
    text = builtins.readFile ./share-screen.sh;
  };
  cli = pkgs.writeShellApplication {
    name = "t3os";
    text = ''
      guide=${./AGENTS.md}
      install_t3=${lib.getExe installT3}
      share_screen="${lib.optionalString pkgs.stdenv.hostPlatform.isLinux (lib.getExe shareScreen)}"
      ${builtins.readFile ./t3os.sh}
    '';
  };
  common = with pkgs; [
    cli
    (pkgs.callPackage ../operator { })
    codex
    opencode
    git
    git-lfs
    gh
    curl
    jq
    ripgrep
    fd
    tmux
    just
    delta
    unzip
    sqlite
    python3
    uv
    nodejs
    pnpm
  ];
  linux = with pkgs; [
    xvfb-run
    xdpyinfo
    xdotool
    xauth
  ];
in
{
  inherit installT3;
  # Link commands only. Do not install a new shell, dotfiles or system units on the host.
  portable = pkgs.buildEnv {
    name = "t3os-portable";
    paths = common ++ lib.optionals pkgs.stdenv.hostPlatform.isLinux linux;
    pathsToLink = [ "/bin" ];
    meta.mainProgram = "t3os";
  };

  # Larger tools for a dedicated machine. Projects can pin their own compilers.
  workstation = with pkgs; [
    bashInteractive
    gcc
    gnumake
    pkg-config
    go
    rustc
    cargo
    bun
    hyperfine
    lazygit
    tig
    tokei
    ccusage
    cloc
    btop
    ffmpeg
    imagemagick
    yt-dlp
    wget
    file
    bc
    dnsutils
    time
    iw
    xterm
    xdg-utils
    chromium
  ];
}
