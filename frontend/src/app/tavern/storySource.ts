export function hasStorySource(params: URLSearchParams) {
    return Boolean(params.get('published') || (params.get('storySeries') && params.get('storyEpisode')));
}
