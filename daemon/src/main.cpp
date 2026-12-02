#include <cstring>
#include <iostream>
#include <string>

#include "syssage/config.hpp"
#include "syssage/daemon.hpp"

namespace {

void print_usage(std::ostream& out) {
  out << "Usage: syssage-daemon [--config PATH] [--init-db] [--version] [--help]\n"
      << "  --config PATH  unified config.toml (default /etc/syssage/config.toml)\n"
      << "  --init-db      create the events database schema, then exit\n";
}

}  // namespace

int main(int argc, char** argv) {
  std::string config_path = "/etc/syssage/config.toml";
  bool init_database_only = false;
  for (int i = 1; i < argc; ++i) {
    const std::string arg = argv[i];
    if (arg == "--config" && i + 1 < argc) {
      config_path = argv[++i];
    } else if (arg.rfind("--config=", 0) == 0) {
      config_path = arg.substr(std::strlen("--config="));
    } else if (arg == "--init-db") {
      init_database_only = true;
    } else if (arg == "--version") {
      std::cout << "syssage-daemon " << SYSSAGE_VERSION << "\n";
      return 0;
    } else if (arg == "--help" || arg == "-h") {
      print_usage(std::cout);
      return 0;
    } else {
      std::cerr << "unknown argument: " << arg << "\n";
      print_usage(std::cerr);
      return 2;
    }
  }

  std::string error;
  const auto config = syssage::load_config(config_path, error);
  if (!config) {
    std::cerr << "syssage-daemon: " << error << "\n";
    return 2;
  }
  return init_database_only ? syssage::initialise_database(*config) : syssage::run_daemon(*config);
}
