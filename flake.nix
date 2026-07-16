{
  description = "Banking-grade company entity resolver development environment";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      system = "x86_64-linux";
      pkgs = import nixpkgs { inherit system; };
    in {
      devShells.${system}.default = pkgs.mkShell {
        packages = with pkgs; [
          python312
          uv
          jdk17_headless
          nodejs_24
          pnpm
          chromium
          postgresql_17
          jq
          curl
          openssl
          just
          process-compose
          docker-compose
          k6
          icu
          pkg-config
          rdkafka
          shellcheck
          syft
        ];

        JAVA_HOME = "${pkgs.jdk17_headless}";
        LD_LIBRARY_PATH = pkgs.lib.makeLibraryPath [ pkgs.icu pkgs.rdkafka ];
        UV_PYTHON = "${pkgs.python312}/bin/python";
        PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD = "1";
        PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH = "${pkgs.chromium}/bin/chromium";

        shellHook = ''
          export PATH="$PWD/.venv/bin:$PWD/node_modules/.bin:$PATH"
          echo "company-resolver dev shell: Python $(python --version 2>&1), Node $(node --version), Java $(java -version 2>&1 | head -n 1)"
        '';
      };
    };
}
