#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
tools="${ANDROID_TOOLS:?}"
platform="${ANDROID_JAR:?}"
deps="${DEPS:?}"
mkdir -p build/classes build/lib
java -jar "$deps/ecj.jar" -1.8 -proc:none -bootclasspath "$platform:$tools/core-lambda-stubs.jar" -classpath "$deps/classes.jar" -d build/classes src/MainActivity.java
"$tools/d8" --min-api 26 --lib "$platform" --output build "$deps/classes.jar" build/classes/uz/chloe/local/*.class
"$tools/aapt" package -f -M AndroidManifest.xml -I "$platform" -A build/assets -F build/base.apk
cd build
cp -r "$deps"/jni/{arm64-v8a,armeabi-v7a,x86_64} lib/
zip -q -r base.apk classes.dex lib
"$tools/zipalign" -f 4 base.apk aligned.apk
"$tools/apksigner" sign --ks "${KEYSTORE:?}" --ks-pass env:KS_PASS --out Chloe.apk aligned.apk
"$tools/apksigner" verify --verbose Chloe.apk
