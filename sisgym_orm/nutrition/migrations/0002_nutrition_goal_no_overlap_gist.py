from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("nutrition", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(
            sql="""
            CREATE EXTENSION IF NOT EXISTS btree_gist;
            ALTER TABLE nutrition_nutritiongoal
            ADD CONSTRAINT nutr_goal_no_overlap_excl
            EXCLUDE USING gist (
                athlete_id WITH =,
                daterange(valid_from, valid_to, '[]') WITH &&
            );
            """,
            reverse_sql="""
            ALTER TABLE nutrition_nutritiongoal
            DROP CONSTRAINT IF EXISTS nutr_goal_no_overlap_excl;
            """,
        ),
    ]
