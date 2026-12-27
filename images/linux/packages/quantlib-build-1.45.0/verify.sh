quantlib-toolchain
g++ --version >/dev/null
cmake --version >/dev/null
ninja --version >/dev/null
ccache --version >/dev/null
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
printf '%s\n' \
  '#include <boost/version.hpp>' \
  '#include <iostream>' \
  'int main() { std::cout << BOOST_LIB_VERSION << "\n"; return 0; }' \
  > "$tmp/check.cpp"
g++ -std=c++17 "$tmp/check.cpp" -o "$tmp/check"
"$tmp/check" | grep -q "1_83"
