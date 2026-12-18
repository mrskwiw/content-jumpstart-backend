/** The bits of a post that decide how an image post is shown (MEDIA-WIZARD-02). */
export interface PostFormatFields {
  content?: string | null;
  postFormat?: string | null;
}

/**
 * True for an image post: its content is an image, the caption optional.
 *
 * @param post - Any post-like object
 */
export function isImagePost(post: PostFormatFields): boolean {
  return post.postFormat === 'image';
}

/**
 * The text to show for a post: its content, or "No caption yet" for a caption-less image post.
 *
 * @param post - Any post-like object
 */
export function displayContent(post: PostFormatFields): string {
  const text = post.content ?? '';
  if (text.trim() || !isImagePost(post)) return text;
  return 'No caption yet';
}
