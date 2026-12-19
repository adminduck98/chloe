# Хлоя для Android

Приложение работает локально на Android 8 и новее. Веса, список тем и ответы входят в APK. Сетевых разрешений нет. При пересоздании экрана история чата очищается. Для публикации видео используется отдельная программа на компьютере.

## Сборка для Linux

Из корня проекта установите зависимости в виртуальное окружение Python и экспортируйте установленный файл `~/.chloe/language/dialogue.pt`.

```bash
python -m pip install -r requirements-training.txt onnx onnxruntime
PYTHONPATH=. python android/export.py
```

Сборка проверена с Java 21, Android Build Tools 35 и Android Platform 35. Переменная `ANDROID_TOOLS` задаёт абсолютный путь к папке с d8 и aapt, `ANDROID_JAR` указывает на android.jar. Положите в каталог `DEPS` следующие зависимости из Maven Central.

- Компилятор `org.eclipse.jdt:ecj:3.38.0` под именем ecj.jar.
- Файл classes.jar и каталог jni из архива `com.microsoft.onnxruntime:onnxruntime-android:1.22.0`.

Укажите абсолютный путь `KEYSTORE` к собственному хранилищу подписи с одним ключом. Передайте пароль через переменную окружения `KS_PASS`. Запустите `bash android/build.sh`. Результат записывается в `android/build/Chloe.apk`. Для обновления поверх установленной версии нужен тот же ключ. Демонстрационный APK подписан временным ключом.
