include(GoogleTest)

add_executable(syssage_tests
  proc_parser_test.cpp
  util_test.cpp
  config_test.cpp
  collectors_test.cpp
  diagnostics_test.cpp
  failed_units_test.cpp
  minute_aggregator_test.cpp
  trigger_engine_test.cpp
  snapshot_builder_test.cpp
  journal_classifier_test.cpp
  deduper_rate_limiter_test.cpp
  storage_test.cpp
  router_test.cpp)
target_link_libraries(syssage_tests PRIVATE syssage_core GTest::gtest_main)
target_compile_definitions(syssage_tests PRIVATE
  SYSSAGE_FIXTURE_DIR="${CMAKE_CURRENT_SOURCE_DIR}/fixtures"
  SYSSAGE_TEST_SCRATCH_DIR="${CMAKE_CURRENT_BINARY_DIR}/scratch")
gtest_discover_tests(syssage_tests DISCOVERY_TIMEOUT 60)
