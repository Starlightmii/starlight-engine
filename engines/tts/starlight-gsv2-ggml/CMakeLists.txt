cmake_minimum_required(VERSION 3.18)
project(starlight_gsv2_ggml LANGUAGES C CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

option(STARLIGHT_CUDA "Build ggml with CUDA backend (SM 8.6 for RTX 3050)" ON)

if(STARLIGHT_CUDA)
    set(GGML_CUDA ON CACHE BOOL "" FORCE)
    set(CMAKE_CUDA_ARCHITECTURES "86" CACHE STRING "" FORCE)
endif()

add_subdirectory(third_party/ggml)

foreach(tgt t2s_ggml sovits_ggml starlight_tts_ggml)
    add_executable(${tgt} src/${tgt}.cpp)
    target_link_libraries(${tgt} PRIVATE ggml)
    if(STARLIGHT_CUDA)
        target_compile_definitions(${tgt} PRIVATE GGML_USE_CUDA)
    endif()
endforeach()
