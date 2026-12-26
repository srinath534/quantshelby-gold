cmake_minimum_required(VERSION 3.16)
project(quantshelby_core LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

add_library(quantshelby_core SHARED quantshelby_core.cpp)

if(MSVC)
  target_compile_options(quantshelby_core PRIVATE /O2 /W3)
else()
  target_compile_options(quantshelby_core PRIVATE -O3 -fPIC -Wall)
endif()
