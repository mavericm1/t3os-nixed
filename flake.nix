{
  description = "T3OS Nixed — agent tools, NixOS fleet modules and a live installer";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";

  inputs.sops-nix = {
    url = "github:Mic92/sops-nix";
    inputs.nixpkgs.follows = "nixpkgs";
  };

  outputs =
    {
      self,
      nixpkgs,
      sops-nix,
    }:
    let
      bootstrap =
        withTailscale:
        nixpkgs.lib.nixosSystem {
          modules = [
            ./installer/bootstrap.nix
            {
              services.tailscale.enable = withTailscale;
              system.extraDependencies = [ sops-nix.outPath ];
            }
          ];
        };
      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "aarch64-darwin"
      ];
      forEachSystem = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
      testTools =
        pkgs: with pkgs; [
          age
          bash
          git
          jq
          openssh
          python3
          sops
        ];
    in
    {
      lib.mkFleet = import ./nix/fleet.nix { inherit nixpkgs sops-nix; };
      nixosModules = {
        default = ./nix/modules/host.nix;
        appliance = ./nix/modules/appliance.nix;
        sops = sops-nix.nixosModules.sops;
      };
      homeModules.default = ./nix/modules/home.nix;

      packages = forEachSystem (
        pkgs:
        let
          tools = import ./nix/tools { inherit pkgs; };
        in
        {
          default = tools.portable;
          inherit (tools) portable;
          fleet = pkgs.callPackage ./nix/operator { };
          init-fleet = pkgs.writeShellApplication {
            name = "t3os-init-fleet";
            runtimeInputs = [
              pkgs.git
              pkgs.coreutils
              pkgs.gnused
            ];
            text = ''
              source=${import ./nix/source.nix pkgs.lib}
              ${builtins.readFile ./nix/init-fleet.sh}
            '';
          };
          test-fleet = pkgs.writeShellApplication {
            name = "t3os-test-fleet";
            runtimeInputs = testTools pkgs ++ [ self.packages.${pkgs.stdenv.hostPlatform.system}.init-fleet ];
            text = ''
              export T3OS_TEST_NIX=1
              exec python3 -B ${import ./nix/source.nix pkgs.lib}/tests/test_fleet.py "$@"
            '';
          };
        }
        // pkgs.lib.optionalAttrs (pkgs.stdenv.hostPlatform.system == "x86_64-linux") {
          iso = self.nixosConfigurations.live.config.system.build.isoImage;
          test-iso = pkgs.writeShellApplication {
            name = "t3os-test-iso";
            runtimeInputs = [
              pkgs.qemu_kvm
              pkgs.openssh
            ];
            text = ''
              exec ${pkgs.python3.withPackages (p: [ p.pexpect ])}/bin/python3 ${./tests/usb.py} \
                --firmware ${pkgs.OVMF.fd}/FV \
                --iso ${self.packages.x86_64-linux.iso}/iso/t3os-nixed-x86_64-linux.iso "$@"
            '';
          };
        }
      );

      devShells = forEachSystem (pkgs: {
        default = pkgs.mkShell {
          packages = [ self.packages.${pkgs.stdenv.hostPlatform.system}.portable ];
        };
      });
      checks = forEachSystem (
        pkgs:
        {
          workflows =
            pkgs.runCommand "t3os-workflow-tests"
              {
                nativeBuildInputs = testTools pkgs;
              }
              ''
                python3 -B -m unittest discover -v -s ${import ./nix/source.nix pkgs.lib}/tests
                touch "$out"
              '';
          portable =
            pkgs.runCommand "t3os-portable-test"
              {
                nativeBuildInputs = [
                  self.packages.${pkgs.stdenv.hostPlatform.system}.portable
                  pkgs.nix
                ];
              }
              ''
                export HOME=$TMPDIR
                t3os doctor
                t3os guide | grep -F 'Try the intended command directly'
                t3os-fleet --help
                touch "$out"
              '';
        }
        // pkgs.lib.optionalAttrs (pkgs.stdenv.hostPlatform.system == "x86_64-linux") {
          module-policy = import ./tests/modules.nix { inherit self nixpkgs pkgs; };
        }
      );
      formatter = forEachSystem (pkgs: pkgs.nixfmt);

      templates.fleet = {
        path = ./templates/fleet;
        description = "One inventory and shared policy for a fleet of NixOS agent boxes";
      };

      nixosConfigurations = {
        bootstrap = bootstrap false;
        live = nixpkgs.lib.nixosSystem {
          specialArgs = {
            target = self.nixosConfigurations.bootstrap.config.system.build.toplevel;
            tailnetTarget = (bootstrap true).config.system.build.toplevel;
          };
          modules = [
            ./installer/live.nix
            { nixpkgs.hostPlatform = "x86_64-linux"; }
          ];
        };
      };
    };
}
