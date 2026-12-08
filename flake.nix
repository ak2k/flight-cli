{
  description = "flight-cli: ITA Matrix Alkali backend wrapper (uv-managed; Nix dev shell optional).";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    pyproject-nix = {
      url = "github:pyproject-nix/pyproject.nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    uv2nix = {
      url = "github:pyproject-nix/uv2nix";
      inputs.pyproject-nix.follows = "pyproject-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    pyproject-build-systems = {
      url = "github:pyproject-nix/build-system-pkgs";
      inputs.pyproject-nix.follows = "pyproject-nix";
      inputs.uv2nix.follows = "uv2nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs = { self, nixpkgs, pyproject-nix, uv2nix, pyproject-build-systems }:
    let
      inherit (nixpkgs) lib;
      systems = [ "aarch64-darwin" "x86_64-darwin" "aarch64-linux" "x86_64-linux" ];
      forAllSystems = lib.genAttrs systems;
      pkgsFor = system: nixpkgs.legacyPackages.${system};

      # Python interpreter follows pyproject.toml's `requires-python`: the
      # first PEP 440 spec is taken as the floor (handles `>=X.Y` and
      # `>=X.Y,<Z.W` shapes). Bump pyproject.toml — shell follows.
      project = pyproject-nix.lib.project.loadPyproject { projectRoot = ./.; };
      lowerBound = lib.head project.requires-python;
      pyAttr =
        "python"
        + toString (builtins.elemAt lowerBound.version.release 0)
        + toString (builtins.elemAt lowerBound.version.release 1);

      # The installable CLI, built from uv.lock so `nix run` resolves exactly
      # what `uv sync` does. `default` leaves out the patchright extra, since
      # the browser rung needs a Chrome the closure does not carry; without it
      # that rung is skipped and the http rung and Matrix still work.
      # `browser` adds the extra for a host that has Chrome installed.
      workspace = uv2nix.lib.workspace.loadWorkspace { workspaceRoot = ./.; };
      lockOverlay = workspace.mkPyprojectOverlay { sourcePreference = "wheel"; };
      sdistOverrides = final: prev: {
        # Ships an sdist only, with no pyproject.toml.
        ratelimit = prev.ratelimit.overrideAttrs (old: {
          nativeBuildInputs = (old.nativeBuildInputs or [ ])
            ++ final.resolveBuildSystem { setuptools = [ ]; };
        });
      };
      pythonSetFor = system:
        let pkgs = pkgsFor system;
        in
        (pkgs.callPackage pyproject-nix.build.packages {
          python = pkgs.${pyAttr};
        }).overrideScope (lib.composeManyExtensions [
          pyproject-build-systems.overlays.wheel
          lockOverlay
          sdistOverrides
        ]);
      venvFor = system:
        (pythonSetFor system).mkVirtualEnv "flight-cli-env" workspace.deps.default;
      browserVenvFor = system:
        (pythonSetFor system).mkVirtualEnv "flight-cli-browser-env"
          (workspace.deps.default // { flight-cli = [ "browser" ]; });
    in
    {
      devShells = forAllSystems (system:
        let
          pkgs = pkgsFor system;
          python = pkgs.${pyAttr};
        in
        {
          default = pkgs.mkShell {
            packages = [
              python
              pkgs.uv
              pkgs.gnumake
            ];

            # uv's bundled python-build-standalone won't link on NixOS;
            # force the Nix-managed interpreter. No-op on Darwin.
            shellHook = ''
              export UV_PYTHON=${python}/bin/python3
              export UV_PYTHON_PREFERENCE=only-system
              ${lib.optionalString pkgs.stdenv.isLinux ''
                # Binary Python wheels with compiled C++ extensions
                # (curl_cffi via httpx-curl-cffi, used for TLS
                # fingerprinting) link against libstdc++.so.6 at
                # runtime. The Nix devShell doesn't expose the host's
                # library paths; surface it from the Nix store.
                export LD_LIBRARY_PATH="${lib.makeLibraryPath [ pkgs.stdenv.cc.cc.lib ]}''${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
              ''}
              echo "🐍 python: $(python3 --version)"
              echo "📦 uv:     $(uv --version)"
            '';
          };
        });

      packages = forAllSystems (system:
        let
          pkgs = pkgsFor system;
          python = pkgs.${pyAttr};
          # A remote test host puts only this env's bin on PATH and clears
          # every UV_* variable first, so the devShell's interpreter pin and
          # library path have to travel inside the uv binary itself. The pin
          # applies on Darwin too, so a uv-managed Python on the host can't
          # outrank the Nix one.
          uv = pkgs.symlinkJoin {
            name = "uv-nix-python";
            paths = [ pkgs.uv ];
            nativeBuildInputs = [ pkgs.makeWrapper ];
            postBuild = ''
              wrapProgram $out/bin/uv \
                --set UV_PYTHON ${python}/bin/python3 \
                --set UV_PYTHON_PREFERENCE only-system \
                ${lib.optionalString pkgs.stdenv.isLinux
                  "--prefix LD_LIBRARY_PATH : ${lib.makeLibraryPath [ pkgs.stdenv.cc.cc.lib ]}"}
            '';
          };
          pythonSet = pythonSetFor system;
          util = pkgs.callPackages pyproject-nix.build.util { };
        in
        {
          # Only `flight` on PATH, not the venv's python and dependency scripts.
          default = util.mkApplication {
            venv = venvFor system;
            package = pythonSet.flight-cli;
          };
          browser = util.mkApplication {
            venv = browserVenvFor system;
            package = pythonSet.flight-cli;
          };

          # What a remote test run needs to sync the locked env and run pytest.
          factory-tools = pkgs.buildEnv {
            name = "factory-tools";
            paths = [ python uv pkgs.git ];
          };
        });

      # Both packaged envs load their compiled extensions (curl_cffi needs
      # libstdc++ on Linux), the CLI imports, and the browser env's bundled
      # node driver starts. Offline: no search runs.
      checks = forAllSystems (system: {
        imports = (pkgsFor system).runCommand "flight-cli-imports" { } ''
          ${venvFor system}/bin/python -I -c 'import curl_cffi, flight_cli.cli'
          ${self.packages.${system}.default}/bin/flight --help > /dev/null
          ${browserVenvFor system}/bin/python -I -c 'import curl_cffi, patchright.sync_api, flight_cli._gf_browser'
          ${browserVenvFor system}/bin/python -I -m patchright --version > /dev/null
          ${self.packages.${system}.browser}/bin/flight --help > /dev/null
          touch $out
        '';
      });

      apps = forAllSystems (system: {
        default = {
          type = "app";
          program = "${self.packages.${system}.default}/bin/flight";
          meta.description = "flight-cli";
        };
      });
    };
}
