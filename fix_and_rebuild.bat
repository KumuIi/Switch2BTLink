@echo off
cd /d "%~dp0"
echo Pushing workflow fix + README update, then re-tagging v1.0 to rebuild the exe...
git add .
git commit -m "Fix CI hang (skip ViGEmBus install during build), add compatibility + contact info"
git push
git tag -d v1.0
git push origin :refs/tags/v1.0
git tag v1.0
git push origin v1.0
echo.
echo Done! The rebuild starts automatically - check the Actions tab.
echo You can delete this fix_and_rebuild.bat afterwards.
pause
