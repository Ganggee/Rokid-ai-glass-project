# 실제 식판 사진 평가 데이터셋 양식 (사진은 Git에 넣지 않음)

`scripts/evaluate_real_meals.py`용 주석 양식입니다. 이 폴더에는 **양식만** 있습니다.
실제 사진은 `sample-data/real/` 등 Git 밖(.gitignore) 폴더에 두세요.

1. 촬영 대상자·식판 사진 사용에 **동의**한 세트만 `consent=yes`. 사람 얼굴·이름표·의료 문서가 찍히지 않게 식판만 촬영.
2. `annotations.csv`를 이 양식대로 사진 폴더에 둡니다. 음식 1개 = 1행.
   - `initial_serving_grams`: 배식 전 저울로 잰 g (모르면 비움)
   - `consumed_grams_weighed`: 식전-식후 무게 차 g (모르면 비움)
   - `eaten_ratio_reference`: 눈으로 판단한 섭취 비율 0..1 (모르면 비움)
3. 실행: `python scripts/evaluate_real_meals.py --dataset <폴더> --check` → 이상 없으면 `--base-url`/`--token`으로 실행.
4. 비어 있는 기준값은 보고서에서도 비어 있습니다(임의로 채우지 않음). 10–20세트 권장.
