

<skills_system priority="1">

## Available Skills

<!-- SKILLS_TABLE_START -->
<usage>
When users ask you to perform tasks, check if any of the available skills below can help complete the task more effectively. Skills provide specialized capabilities and domain knowledge.

How to use skills:
- Invoke: `npx openskills read <skill-name>` (run in your shell)
  - For multiple: `npx openskills read skill-one,skill-two`
- The skill content will load with detailed instructions on how to complete the task
- Base directory provided in output for resolving bundled resources (references/, scripts/, assets/)

Usage notes:
- Only use skills listed in <available_skills> below
- Do not invoke a skill that is already loaded in your context
- Each skill invocation is stateless
</usage>

<available_skills>

<skill>
<name>animator-skill</name>
<description>Motion prompt methodology and templates for converting static storyboards into video model-ready motion prompts. Provides dialogue decomposition, audio control, and second-level timeline guidance for first-frame-to-video workflows.</description>
<location>project</location>
</skill>

<skill>
<name>film-storyboard-skill</name>
<description>Professional film storyboard methodology and prompt writing guide for generating high-quality beat breakdowns and visual prompts. Provides templates, methodology, and Gemini image generation guidelines for 16-grid (4×4) storyboard workflow.</description>
<location>project</location>
</skill>

<skill>
<name>storyboard-review-skill</name>
<description>Storyboard review checklist and quality standards for director approval of all storyboard outputs. Provides comprehensive checklists for beat breakdowns, grid prompts, and motion prompts to ensure quality meets methodology standards.</description>
<location>project</location>
</skill>

</available_skills>
<!-- SKILLS_TABLE_END -->

</skills_system>
