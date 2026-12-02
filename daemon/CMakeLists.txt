cmake_minimum_required(VERSION 3.16)
project(syssage_daemon VERSION 0.1.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)
if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
  set(CMAKE_BUILD_TYPE RelWithDebInfo)
endif()

option(SYSSAGE_BUILD_TESTS "Build the GoogleTest unit tests" ON)
option(SYSSAGE_SANITIZE "Build with AddressSanitizer + UndefinedBehaviorSanitizer" OFF)

include(FetchContent)
set(FETCHCONTENT_QUIET ON)
set(_syssage_system_arg "")
if(CMAKE_VERSION VERSION_GREATER_EQUAL 3.25)
  set(_syssage_system_arg SYSTEM)
endif()

# ---- third-party: find_package first, FetchContent fallback -------------------------------------
find_package(Threads REQUIRED)
find_package(SQLite3 REQUIRED)

find_package(spdlog QUIET)
if(NOT spdlog_FOUND)
  set(SPDLOG_BUILD_EXAMPLE OFF CACHE BOOL "" FORCE)
  set(SPDLOG_BUILD_TESTS OFF CACHE BOOL "" FORCE)
  set(SPDLOG_INSTALL OFF CACHE BOOL "" FORCE)
  FetchContent_Declare(spdlog
    GIT_REPOSITORY https://github.com/gabime/spdlog.git
    GIT_TAG v1.14.1
    GIT_SHALLOW TRUE
    ${_syssage_system_arg})
  FetchContent_MakeAvailable(spdlog)
endif()

find_package(nlohmann_json QUIET)
if(NOT nlohmann_json_FOUND)
  set(JSON_Install OFF CACHE BOOL "" FORCE)
  FetchContent_Declare(nlohmann_json
    GIT_REPOSITORY https://github.com/nlohmann/json.git
    GIT_TAG v3.11.3
    GIT_SHALLOW TRUE
    ${_syssage_system_arg})
  FetchContent_MakeAvailable(nlohmann_json)
endif()

find_package(tomlplusplus QUIET)
if(NOT tomlplusplus_FOUND)
  FetchContent_Declare(tomlplusplus
    GIT_REPOSITORY https://github.com/marzer/tomlplusplus.git
    GIT_TAG v3.4.0
    GIT_SHALLOW TRUE
    ${_syssage_system_arg})
  FetchContent_MakeAvailable(tomlplusplus)
endif()

# ---- libsystemd: pkg-config first, then sysroot / runtime-library fallback ---------------------
find_package(PkgConfig QUIET)
set(_syssage_systemd_found FALSE)
if(PkgConfig_FOUND)
  pkg_check_modules(SYSTEMD QUIET IMPORTED_TARGET libsystemd)
  if(SYSTEMD_FOUND)
    add_library(syssage_systemd INTERFACE)
    target_link_libraries(syssage_systemd INTERFACE PkgConfig::SYSTEMD)
    set(_syssage_systemd_found TRUE)
  endif()
endif()
if(NOT _syssage_systemd_found)
  find_path(SYSTEMD_INCLUDE_DIR systemd/sd-journal.h
    HINTS $ENV{SYSSAGE_SYSROOT}/usr/include $ENV{HOME}/.local/syssage-sysroot/usr/include)
  find_library(SYSTEMD_LIBRARY NAMES systemd libsystemd.so.0
    HINTS /usr/lib/x86_64-linux-gnu /usr/lib64 /usr/lib /lib/x86_64-linux-gnu)
  if(NOT SYSTEMD_INCLUDE_DIR OR NOT SYSTEMD_LIBRARY)
    message(FATAL_ERROR
      "libsystemd not found (need sd-journal.h, sd-bus.h, sd-daemon.h and libsystemd). "
      "Install libsystemd-dev or set SYSSAGE_SYSROOT.")
  endif()
  message(STATUS "libsystemd: ${SYSTEMD_LIBRARY} (headers: ${SYSTEMD_INCLUDE_DIR})")
  add_library(syssage_systemd INTERFACE)
  target_include_directories(syssage_systemd SYSTEM INTERFACE ${SYSTEMD_INCLUDE_DIR})
  target_link_libraries(syssage_systemd INTERFACE ${SYSTEMD_LIBRARY})
endif()

# ---- common compile options ---------------------------------------------------------------------
add_library(syssage_options INTERFACE)
target_compile_options(syssage_options INTERFACE -Wall -Wextra -Wpedantic -Werror)
if(SYSSAGE_SANITIZE)
  target_compile_options(syssage_options INTERFACE
    -fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-omit-frame-pointer -g)
  target_link_options(syssage_options INTERFACE -fsanitize=address,undefined)
endif()

# ---- core library (everything except main.cpp) --------------------------------------------------
add_library(syssage_core STATIC
  src/types.cpp
  src/config.cpp
  src/reactor.cpp
  src/daemon.cpp
  src/util/fd.cpp
  src/util/proc_parser.cpp
  src/util/time.cpp
  src/util/json.cpp
  src/collectors/collector.cpp
  src/collectors/cpu_mem.cpp
  src/collectors/psi.cpp
  src/collectors/disk.cpp
  src/collectors/network.cpp
  src/collectors/processes.cpp
  src/collectors/journal.cpp
  src/collectors/failed_units.cpp
  src/collectors/inventory.cpp
  src/collectors/diagnostics.cpp
  src/collectors/service_history.cpp
  src/pipeline/minute_aggregator.cpp
  src/pipeline/trigger_engine.cpp
  src/pipeline/snapshot_builder.cpp
  src/pipeline/deduper.cpp
  src/pipeline/rate_limiter.cpp
  src/storage/sqlite_db.cpp
  src/storage/schema.cpp
  src/storage/event_store.cpp
  src/storage/metrics_store.cpp
  src/storage/writer_thread.cpp
  src/storage/retention.cpp)
target_include_directories(syssage_core PUBLIC include)
target_compile_definitions(syssage_core PUBLIC SYSSAGE_VERSION="${PROJECT_VERSION}")
target_link_libraries(syssage_core PUBLIC
  syssage_options spdlog::spdlog nlohmann_json::nlohmann_json
  SQLite::SQLite3 syssage_systemd Threads::Threads ${CMAKE_DL_LIBS})
if(TARGET tomlplusplus::tomlplusplus)
  target_link_libraries(syssage_core PUBLIC tomlplusplus::tomlplusplus)
else()
  target_link_libraries(syssage_core PUBLIC tomlplusplus_tomlplusplus)
endif()

add_executable(syssage-daemon src/main.cpp)
target_link_libraries(syssage-daemon PRIVATE syssage_core)

install(TARGETS syssage-daemon RUNTIME DESTINATION bin)

# ---- tests --------------------------------------------------------------------------------------
if(SYSSAGE_BUILD_TESTS)
  enable_testing()
  find_package(GTest QUIET)
  if(NOT GTest_FOUND)
    set(INSTALL_GTEST OFF CACHE BOOL "" FORCE)
    set(BUILD_GMOCK OFF CACHE BOOL "" FORCE)
    FetchContent_Declare(googletest
      GIT_REPOSITORY https://github.com/google/googletest.git
      GIT_TAG v1.14.0
      GIT_SHALLOW TRUE
      ${_syssage_system_arg})
    FetchContent_MakeAvailable(googletest)
  endif()
  add_subdirectory(tests)
endif()
