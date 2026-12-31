cmake_minimum_required(VERSION 3.22)
project(station_driver LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()

# Treat every warning as an error.
add_compile_options(-Wall -Wextra -Werror)

# Sanitizers find memory errors and undefined behaviour while running.
option(SANITIZE "Build with address and undefined sanitizers" OFF)
if(SANITIZE)
  add_compile_options(-fsanitize=address,undefined -fno-sanitize-recover=all)
  add_link_options(-fsanitize=address,undefined)
endif()

add_library(driver_lib
  src/connection.cpp
  src/handoff.cpp
  src/line_io.cpp
  src/modbus.cpp
)
target_include_directories(driver_lib PUBLIC src)

add_executable(station_driver src/main.cpp)
target_link_libraries(station_driver driver_lib)

option(BUILD_TESTS "Build the tests (needs GoogleTest)" ON)
if(BUILD_TESTS)
  enable_testing()
  find_package(GTest REQUIRED)
  find_package(Threads REQUIRED)
  include(GoogleTest)
  add_executable(driver_tests
    tests/test_connection.cpp
    tests/test_modbus.cpp
  )
  target_link_libraries(driver_tests
    driver_lib GTest::gtest_main Threads::Threads)
  gtest_discover_tests(driver_tests)
endif()
