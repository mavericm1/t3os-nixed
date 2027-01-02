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
        encrypted: withTailscale:
        nixpkgs.lib.nixosSystem {
          specialArgs = { inherit encrypted; };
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
      lib.enrolledHost = import ./nix/enrolled-host.nix;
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
          moonlight = pkgs.moonlight-qt;
          vncviewer = pkgs.tigervnc;
          inherit (import ./nix/management.nix { inherit pkgs; })
            manage
            fleet
            init-fleet
            custom-iso
            download-iso
            ;
          test-fleet = pkgs.writeShellApplication {
            name = "t3os-test-fleet";
            runtimeInputs = testTools pkgs ++ [ self.packages.${pkgs.stdenv.hostPlatform.system}.init-fleet ];
            text = ''
              export T3OS_TEST_NIX=1
              exec python3 -B ${import ./nix/source.nix pkgs.lib}/tests/test_fleet.py "$@"
            '';
          };
        }
        // pkgs.lib.optionalAttrs pkgs.stdenv.hostPlatform.isLinux {
          hardware = import ./nix/hardware-tool.nix { inherit pkgs; };
        }
        // pkgs.lib.optionalAttrs (pkgs.stdenv.hostPlatform.system == "x86_64-linux") {
          iso = self.nixosConfigurations.live.config.system.build.isoImage;
          test-deployment = import ./tests/deployment.nix { inherit pkgs; };
          test-spaces = import ./tests/spaces.nix { inherit pkgs; };
          test-iso = pkgs.writeShellApplication {
            name = "t3os-test-iso";
            runtimeInputs = [
              self.packages.x86_64-linux.custom-iso
              pkgs.qemu_kvm
              pkgs.openssh
            ];
            text = ''
              exec ${pkgs.python3.withPackages (p: [ p.pexpect ])}/bin/python3 ${./tests}/usb.py \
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
                nativeBuildInputs = testTools pkgs ++ [ pkgs.libisoburn ];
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
        bootstrap = bootstrap false false;
        live = nixpkgs.lib.nixosSystem {
          specialArgs = {
            targets = {
              plain = self.nixosConfigurations.bootstrap.config;
              plain-tailnet = (bootstrap false true).config;
              encrypted = (bootstrap true false).config;
              encrypted-tailnet = (bootstrap true true).config;
            };
          };
          modules = [
            ./installer/live.nix
            { nixpkgs.hostPlatform = "x86_64-linux"; }
          ];
        };
      };
    };
}
